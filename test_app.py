"""Self-check for scoring and per-user isolation. Run: python test_app.py (no network needed)."""
import logging, os, sys, tempfile
from email.utils import parsedate_to_datetime
import numpy as np
from flask import Response

import app as m

m.DB_PATH = os.path.join(tempfile.mkdtemp(), "test.db")
m.init_db()
m.app.config['TESTING'] = True
assert m.app.config['SESSION_COOKIE_SECURE'] and m.app.config['SESSION_COOKIE_SAMESITE'] == 'Lax'
m.app.config['SESSION_COOKIE_SECURE'] = False  # the test client speaks plain http

# Genre vector: TMDB's "Science Fiction" must count as our "Sci-Fi"
vec = m.get_movie_vector({'imdbID': 'tmdb_1', 'Genre': 'Science Fiction, Action'})
assert vec[m.GENRES.index('Sci-Fi')] == 1 and vec[m.GENRES.index('Action')] == 1, vec

# Tastes are per user and read back from the DB; an undone like leaves nothing behind
m.movie_vectors['tmdb_2'] = np.eye(m.VECTOR_LEN)[m.GENRES.index('Horror')]
m.set_reaction(1, 'tmdb_2', 'like')
m.set_reaction(2, 'tmdb_2', 'dislike')
assert m.load_user_q_values(1)[0][m.GENRES.index('Horror')] == 1
assert m.load_user_q_values(2)[0][m.GENRES.index('Horror')] == -1
assert m.load_user_q_values(3) == []
m.set_reaction(1, 'tmdb_2', 'undo'), m.set_reaction(2, 'tmdb_2', 'undo')
assert m.load_user_q_values(1) == m.load_user_q_values(2) == []

# Tastes saved when there were 12 genres still count, once, and keep their order. Rating again replaces them in full
old = [0.0] * 15
old[m.GENRES.index('Action')], old[12], old[13] = 1.0, 0.5, 0.25
with m.sqlite3.connect(m.DB_PATH) as conn:
    conn.executemany("INSERT INTO q_table_users VALUES (4, ?, ?)", [('tmdb_6', m.json.dumps(old)), ('tmdb_7', m.json.dumps(old))])
    conn.execute("INSERT INTO ratings (user_id, imdb_id, rating) VALUES (4, 'tmdb_6', 5)")
m.init_db(), m.init_db()
kept = m.load_user_q_values(4)
assert len(kept) == 2 and kept[0][m.GENRES.index('Action')] == 1 and kept[0][len(m.GENRES):].tolist() == [0.5, 0.25, 0] and kept[0].sum() == 1.75
assert m.get_favorites(4) == ['tmdb_7', 'tmdb_6']
m.movie_vectors['tmdb_6'] = np.eye(m.VECTOR_LEN)[m.GENRES.index('War')]
m.save_taste(4, 'tmdb_6')
again = np.sum(m.load_user_q_values(4), axis=0)
assert again[m.GENRES.index('War')] == 1 and again[m.GENRES.index('Action')] == 1 and m.get_favorites(4) == ['tmdb_6', 'tmdb_7']

def enter(browser, user_id):
    """Sign this browser in as this user, without an account."""
    with m.sqlite3.connect(m.DB_PATH) as conn:
        conn.execute("INSERT OR REPLACE INTO logins VALUES (?, ?, ?)", (f'test {user_id}', user_id, int(m.time.time())))
    with browser.session_transaction() as s:
        s.update(user_id=user_id, login=f'test {user_id}')

client = m.app.test_client()
real_format, real_details = m.format_movie, m.get_movie_details

# Logged-out writes are refused
assert client.post('/feedback', data={'imdb_id': 'tmdb_2', 'action': 'like'}).status_code == 302
with m.sqlite3.connect(m.DB_PATH) as conn:
    assert conn.execute("SELECT COUNT(*) FROM preferences").fetchone()[0] == 0

# Feedback is saved under the logged-in user
enter(client, 7)
client.post('/feedback', data={'imdb_id': 'tmdb_2', 'action': 'like'})
with m.sqlite3.connect(m.DB_PATH) as conn:
    assert conn.execute("SELECT user_id FROM preferences").fetchall() == [(7,)]

# Rating redirects back to the movie page, not to the Referer
r = client.post('/rate', data={'imdb_id': 'tmdb_2', 'rating': '5'}, headers={'Referer': 'https://evil.example'})
assert r.headers['Location'].endswith('/movie/tmdb_2'), r.headers['Location']

# Repeats never count twice, switching replaces, undo removes
def horror(user_id):
    return sum(q[m.GENRES.index('Horror')] for q in m.load_user_q_values(user_id))
def react(action, path='/feedback', movie='tmdb_2'):
    return client.post(path, data={'imdb_id': movie, 'action': action}, headers={'X-Requested-With': 'XMLHttpRequest'})
enter(client, 8)
for action, expected in [('like', 1), ('like', 1), ('dislike', -1), ('undo', 0), ('undo', 0)]:
    assert react(action).json == {'success': True}
    assert horror(8) == expected, (action, horror(8))
assert react('junk').status_code == 400 and react('undo', '/swipe').status_code == 400

# Discover saves the swipe and never sends back a card the browser already holds
real_section, m._fetch_section = m._fetch_section, lambda path, params, limit, exclude_ids: []
real_popular, m.fetch_popular_movies = m.fetch_popular_movies, lambda limit=10, exclude_imdb_ids=None: [
    {'imdb_id': i} for i in ('tmdb_2', 'tmdb_3', 'tmdb_4') if i not in exclude_imdb_ids]
r = client.post('/swipe', data={'imdb_id': 'tmdb_2', 'action': 'like', 'shown': 'tmdb_2,tmdb_3'})
assert r.json == {'success': True, 'movies': [{'imdb_id': 'tmdb_4'}]} and horror(8) == 1, r.json

# Skip changes no taste and stays out of Discover, but Home may still suggest the movie. Undo and a later like both work
react('undo')
r = react('skip', '/swipe')
assert r.status_code == 200 and {x['imdb_id'] for x in r.json['movies']} == {'tmdb_3', 'tmdb_4'}, r.json
assert m.load_user_q_values(8) == [] and m.get_seen_ids(8) == set() and m.get_seen_ids(8, skipped=True) == {'tmdb_2'}
react('undo')
assert m.get_seen_ids(8, skipped=True) == set()
react('skip', '/swipe'), react('like')
assert horror(8) == 1 and m.get_seen_ids(8) == {'tmdb_2'}

# A changed rating replaces the old one, and the movie page remembers it
m.movie_cache['tmdb_2'] = {'Title': 'Test', 'Runtime': 136, 'imdbRating': 8.268, 'Language': 'en'}
real_providers, m.get_streaming_providers = m.get_streaming_providers, lambda *a, **k: []
enter(client, 9)
client.post('/rate', data={'imdb_id': 'tmdb_2', 'rating': '5'})
client.post('/rate', data={'imdb_id': 'tmdb_2', 'rating': '4'})
assert horror(9) == 0.5, horror(9)
page = client.get('/movie/tmdb_2').text
assert 'value="4" checked' in page and '2 h 16 min' in page and '8.3' in page and '8.268' not in page
assert [m.format_runtime(x) for x in (45, 60, 136)] == ['45 min', '1 h', '2 h 16 min']

# The movie page names the director and first five cast members. Rows saved without them are fetched again, or shown as they are while TMDB is down
with m.sqlite3.connect(m.DB_PATH) as conn:
    conn.execute("INSERT INTO movie_cache (imdb_id, details) VALUES ('tmdb_6', ?)", (m.json.dumps({'Title': 'Old row', 'Backdrop': '', 'Director': 'N/A'}),))
real_get, m.tmdb_get = m.tmdb_get, lambda path, **params: None
page = client.get('/movie/tmdb_6')
assert page.status_code == 200 and 'Old row' in page.text and 'Directed by' not in page.text
crew = [{'name': 'Writer W', 'job': 'Writer'}, {'name': 'Dir A', 'job': 'Director'}, {'name': 'Dir B', 'job': 'Director'}]
m.tmdb_get = lambda path, **params: {'title': 'New row', 'credits': {'crew': crew, 'cast': [{'name': f'Actor {n}'} for n in range(7)]}}
page = client.get('/movie/tmdb_6').text
assert '<dd>Dir A, Dir B</dd>' in page and '<dd>Actor 0, Actor 1, Actor 2, Actor 3, Actor 4<a ' in page, page
m.movie_cache.pop('tmdb_6')
m.tmdb_get = None   # saved now, so a restart needs no TMDB call
assert client.get('/movie/tmdb_6').text == page
m.tmdb_get = lambda path, **params: {'title': 'No credits'}
page = client.get('/movie/tmdb_7').text
assert 'No credits' in page and 'Directed by' not in page and '<dt>Cast' not in page

# The full cast has its own page: everyone, with their role, and a plain tile when there is no photo
assert '<a href="/movie/tmdb_6/cast">See full cast</a>' in client.get('/movie/tmdb_6').text
people = [{'name': f'Actor {n}', 'character': '<Hero>' if n else None, 'profile_path': '/p.jpg' if n else None} for n in range(30)]
m.tmdb_get = lambda path, **params: {'cast': people} if path == '/movie/6/credits' else None
page = client.get('/movie/tmdb_6/cast').text
assert page.count('<strong>') == 30 and page.count('&lt;Hero&gt;') == 29 and page.count('/w185/p.jpg') == 29 and page.count('<span class="poster">') == 1
m.tmdb_get = lambda path, **params: None
assert client.get('/movie/tmdb_6/cast').status_code == client.get('/movie/x/cast').status_code == 404
assert m.app.test_client().get('/movie/tmdb_6/cast').location.endswith('/landing')
m.tmdb_get = real_get

# List results carry genre ids, not names
fmt = m.format_movie({'imdb_id': 'tmdb_5', 'title': 'T', 'poster_path': '/x.jpg', 'genre_ids': [878, 28], 'vote_average': 7.583})
assert fmt['genres'] == ['Action', 'Sci-Fi'] and fmt['rating'] == '7.6', fmt

# The reason names at most two liked genres, strongest first, and never one the user dislikes
taste = [('Sci-Fi', 3), ('Action', 1), ('Drama', 1), ('Horror', -2)]
assert m.match_reason(['Drama', 'Action', 'Science Fiction'], taste) == 'Sci-Fi and Action'
assert m.match_reason(['Horror'], taste) == ''

# Every page renders, with and without movies
movie = {**fmt, 'backdrop': '/b.jpg', 'overview': 'Plot'}
enter(client, 12)
real_home = m.build_home_sections
m.build_home_sections = lambda kind: [{'title': 'Top picks for you', 'personal': True, 'movies': [
    {**movie, 'title': 'No still', 'backdrop': ''}, *({**movie, 'title': f'Film {n}'} for n in range(7))]}]
home = client.get('/').text
assert home.count('<article class="pick') == 5 and home.count('class="pick on"') == 1 and home.count('Picked for you') == 8
assert [t for t in ('No still', *(f'Film {n}' for n in range(7))) if f'<h3>{t}' in home] == ['No still', 'Film 5', 'Film 6']   # slides are not repeated in the row
m.build_home_sections = lambda kind: [{'title': 'Highest rated', 'movies': [movie]}]
home = client.get('/').text
assert home.count('<article class="pick') == 1 and 'class="slide-dot"' not in home   # one movie needs no controls
m.build_home_sections = lambda kind: []
assert "can't load movies" in client.get('/').text.replace('&#39;', "'") and "can't load series" in client.get('/series').text.replace('&#39;', "'")
assert client.get('/search').status_code == 200
m.landing_cache.update(movies=[movie, {**movie, 'imdb_id': 'tmdb_55'}], timestamp=m.time.time())
visitor = m.app.test_client()
page = visitor.get('/landing').text
assert 'id="deck-movies"' in page and 'data-swipe-url' not in page   # trying it out never saves
assert page.count('still dim on"') == 1 and page.count('still dim"') == 1   # one film shows, the others wait
assert '/b.jpg' in visitor.get('/login').text
m.landing_cache.update(movies=[], timestamp=0)
assert visitor.get('/landing').status_code == 200 and visitor.get('/login').status_code == 200

# Phones can install the site: every page points to the manifest, and each icon it names is served in the size it claims
r = visitor.get(m.re.search(r'<link rel="manifest" href="([^"]+)"', visitor.get('/landing').text)[1])
assert r.status_code == 200 and r.json['display'] == 'standalone' and r.json['start_url'] == r.json['scope'] == '/'
for icon in r.json['icons']:
    png = visitor.get(icon['src']).data
    assert png[:8] == b'\x89PNG\r\n\x1a\n' and '%dx%d' % (int.from_bytes(png[16:20], 'big'), int.from_bytes(png[20:24], 'big')) == icon['sizes'], icon
assert {'192x192', '512x512'} == {icon['sizes'] for icon in r.json['icons']} and any(icon.get('purpose') == 'maskable' for icon in r.json['icons'])

# Unknown pages and movies are real 404s, for visitors too
m.get_movie_details = lambda imdb_id: {}
assert client.get('/movie/tmdb_0').status_code == 404
r = m.app.test_client().get('/nope')
assert r.status_code == 404 and 'Sign in' in r.text and 'Sign out' not in r.text

# A failed login keeps the username
assert 'value="harsh"' in m.app.test_client().post('/login', data={'username': 'harsh', 'password': 'wrong'}).text

# Sign-up rejects weak input and look-alike names; it never creates the account
def auth(path, username, password):
    c = m.app.test_client()
    return c.post(path, data={'username': username, 'password': password})
def user_count():
    with m.sqlite3.connect(m.DB_PATH) as conn:
        return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
for name, pw in [('', 'long enough'), ('   ', 'long enough'), ('a' * 31, 'long enough'), ('a b', 'long enough'), ('newbie', ''), ('newbie', '7 chars')]:
    assert auth('/register', name, pw).status_code == 200 and user_count() == 0, (name, pw)
assert auth('/register', 'Newbie_1', 'long enough').status_code == 302 and user_count() == 1
r = auth('/register', 'newbie_1', 'long enough')
assert user_count() == 1 and 'taken' in r.text and 'value="newbie_1"' in r.text

# Accounts made before these rules still work: short password, odd name, names differing only by case
with m.sqlite3.connect(m.DB_PATH) as conn:
    for name, pw in [('old user!', 'x'), ('Twin', 'first'), ('twin', 'second')]:
        conn.execute("INSERT INTO users (username, password) VALUES (?, ?)", (name, m.generate_password_hash(pw)))
for name, pw in [('old user!', 'x'), ('Twin', 'first'), ('twin', 'second'), ('NEWBIE_1 ', 'long enough')]:
    assert auth('/login', name, pw).status_code == 302, name

# Five wrong passwords lock that username only, in any case, until 15 minutes pass; a good login clears the count
assert [auth('/login', 'Newbie_1', 'wrong').status_code for _ in range(4)] == [200] * 4
assert auth('/login', 'newbie_1', 'long enough').status_code == 302
assert [auth('/login', n, 'wrong').status_code for n in ('Newbie_1', 'newbie_1', 'Newbie_1', 'NEWBIE_1', 'newbie_1', 'newbie_1')] == [200] * 5 + [429]
assert auth('/login', 'Newbie_1', 'long enough').status_code == 429
assert auth('/login', 'twin', 'second').status_code == 302
with m.sqlite3.connect(m.DB_PATH) as conn:
    conn.execute("UPDATE attempts SET at = at - ?", (m.LOGIN_LOCK_SECONDS,))
assert auth('/login', 'Newbie_1', 'long enough').status_code == 302

# A stranger's wrong guesses lock only the stranger out, until many addresses guess together
limits, m.MAX_ADDRESS_ATTEMPTS, m.MAX_NAME_ATTEMPTS = (m.MAX_ADDRESS_ATTEMPTS, m.MAX_NAME_ATTEMPTS), 12, 12   # lower, as every try hashes a password
def try_login(name, password, address):
    return m.app.test_client().post('/login', data={'username': name, 'password': password}, headers={'X-Real-IP': address}).status_code
assert [try_login('Newbie_1', 'wrong', '6.6.6.6') for _ in range(6)] == [200] * 5 + [429] and try_login('Newbie_1', 'long enough', '7.7.7.7') == 302
assert try_login('Newbie_1', 'long enough', '6.6.6.6') == 429
assert [try_login('Newbie_1', 'wrong', f'8.8.8.{n // 5}') for n in range(8)].count(200) == 7 and try_login('Newbie_1', 'long enough', '7.7.7.7') == 429
# One address gets so many tries in all, new accounts included; other addresses go on
before = user_count()
tries = [m.app.test_client().post('/register', data={'username': f'many_{n}', 'password': 'long enough'}, headers={'X-Real-IP': '9.9.9.9'}).status_code for n in range(14)]
assert tries == [302] * 12 + [429] * 2 and user_count() == before + 12
assert try_login('twin', 'second', '9.9.9.9') == 429 and try_login('twin', 'second', '7.7.7.7') == 302
with m.sqlite3.connect(m.DB_PATH) as conn:
    conn.execute("DELETE FROM attempts")
m.MAX_ADDRESS_ATTEMPTS, m.MAX_NAME_ATTEMPTS = limits
# An unknown name costs a password check too, so the time doesn't tell which names exist
checks, real_check = [], m.check_password_hash
m.check_password_hash = lambda *a: checks.append(a) or real_check(*a)
assert auth('/login', 'nobody_here', 'wrong').status_code == 200 and len(checks) == 1
m.check_password_hash = real_check
# Nobody can send us more than a form holds
assert m.app.test_client().post('/login', data={'username': 'x', 'password': 'y' * 200_000}).status_code == 413

# Signing in or up lasts 30 days, set once: later pages never send the cookie again. Sign out deletes it
def cookie_days(r):
    expires = m.re.search(r'^session=[^;]+;.*Expires=([^;]+)', r.headers.get('Set-Cookie', ''))
    return expires and round((parsedate_to_datetime(expires[1]).timestamp() - m.time.time()) / 86400, 2)
assert cookie_days(auth('/register', 'stays_in', 'long enough')) == 30
c = m.app.test_client()
assert cookie_days(c.post('/login', data={'username': 'stays_in', 'password': 'long enough'})) == 30
assert all('Set-Cookie' not in c.get(path).headers for path in ('/search', '/my-movies', '/static/app.css'))
copied, inside = m.app.test_client(), lambda browser: browser.get('/search').status_code == 200
copied.set_cookie('session', c.get_cookie('session').value)
laptop = m.app.test_client()
laptop.post('/login', data={'username': 'stays_in', 'password': 'long enough'})
assert inside(copied) and inside(laptop)
r = c.post('/logout')
assert not inside(copied) and inside(laptop)   # a copy of the cookie ends with it, other devices stay in
assert r.headers['Set-Cookie'].startswith('session=;') and c.get_cookie('session') is None and c.get('/search').location.endswith('/landing')

# A new password needs the old one, and signs every other device out
def change(browser, old, new):
    return browser.post('/password', data={'password': old, 'new_password': new})
c.post('/login', data={'username': 'stays_in', 'password': 'long enough'})
copied.set_cookie('session', c.get_cookie('session').value)
assert m.app.test_client().get('/password').location.endswith('/landing') and 'value="stays_in"' in c.get('/password').text
assert 'your current password' in change(c, 'a wrong one', 'even longer').text and 'at least 8' in change(c, 'long enough', 'short').text
assert inside(laptop) and auth('/login', 'stays_in', 'long enough').status_code == 302
assert change(c, 'long enough', 'even longer').status_code == 302 and inside(c) and not inside(laptop) and not inside(copied)
assert [auth('/login', 'stays_in', pw).status_code for pw in ('long enough', 'even longer')] == [200, 302]
# A login also ends here after 30 days, whatever the cookie says
with m.sqlite3.connect(m.DB_PATH) as conn:
    conn.execute("UPDATE logins SET at = at - ?", (m.LOGIN_SECONDS,))
assert not inside(c)

# Forms from other websites are refused and change nothing; our own still work
enter(client, 10)
for headers, status in [({'Sec-Fetch-Site': 'cross-site'}, 403), ({'Sec-Fetch-Site': 'same-site'}, 403),
                        ({'Origin': 'https://evil.example'}, 403), ({'Origin': 'null'}, 403),
                        ({'Sec-Fetch-Site': 'same-origin'}, 302), ({'Origin': 'http://localhost'}, 302)]:
    react('undo')
    r = client.post('/feedback', data={'imdb_id': 'tmdb_2', 'action': 'like'}, headers=headers)
    assert r.status_code == status and horror(10) == (status == 302), (headers, r.status_code, horror(10))
assert client.get('/logout').status_code == 405   # an image tag on another site can't log you out
assert client.post('/logout', headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
assert client.get('/movie/tmdb_2').status_code != 302   # still logged in
assert client.post('/logout').status_code == 302 and client.get('/swipe').status_code == 302

# The TMDB key never reaches the logs, tracebacks included
m.TMDB_API_KEY = 'secret123'
try:
    raise ValueError('GET /3/movie/1?api_key=secret123 failed')
except ValueError:
    record = m.logger.makeRecord('app', 40, 'f', 1, 'url %s', ('?api_key=secret123',), sys.exc_info())
for handler in logging.getLogger().handlers:
    assert 'secret123' not in handler.format(record) and 'ValueError' in handler.format(record)

# Disliking many 8/10 films must not push good films below bad ones
i = m.GENRES.index
for n in range(10):
    m.movie_vectors[f'tmdb_9{n}'] = np.concatenate([np.eye(len(m.GENRES))[i('Drama')], [0.8, 1, 0]])
    m.set_reaction(11, f'tmdb_9{n}', 'dislike')
pref = np.sum(m.load_user_q_values(11), axis=0)
ranked = [mv['title'] for _, mv in m._score_candidates([
    {'imdb_id': 'tmdb_21', 'title': 'bad comedy', 'Genre': 'Comedy', 'vote_average': 5.0, 'release_date': '2010-01-01'},
    {'imdb_id': 'tmdb_22', 'title': 'good drama', 'Genre': 'Drama', 'vote_average': 9.0, 'release_date': '2010-01-01'},
    {'imdb_id': 'tmdb_23', 'title': 'good comedy', 'Genre': 'Comedy', 'vote_average': 9.0, 'release_date': '2010-01-01'},
    {'imdb_id': 'tmdb_24', 'title': 'good new comedy', 'Genre': 'Comedy', 'vote_average': 9.0, 'release_date': '2025-01-01'}], pref)]
assert ranked == ['good new comedy', 'good comedy', 'bad comedy', 'good drama'], ranked

# List results carry enough to score a movie: no extra TMDB call per movie, and none when it is liked
def no_details(imdb_id):
    raise AssertionError('asked TMDB for details')
m.get_movie_details = no_details
m.format_movie({'imdb_id': 'tmdb_31', 'title': 'T', 'poster_path': '/x.jpg', 'genre_ids': [878], 'vote_average': 8, 'release_date': '2020-01-01'})
assert m.movie_vectors['tmdb_31'][i('Sci-Fi')] == 1 and m.movie_vectors['tmdb_31'][len(m.GENRES)] == 0.8

# One failed TMDB call is a hiccup. After two in a row TMDB is left alone, then tried again after the pause
class Answer:
    status_code = 200
    json = staticmethod(lambda: {'ok': 1})
calls = []
def broken(*a, **k):
    calls.append(1)
    raise m.requests.ConnectionError('down')
for get, answer in ((broken, None), (lambda *a, **k: Answer, {'ok': 1}), (broken, None), (broken, None)):
    m.http_session.get = get
    assert m.tmdb_get('/x') == answer
assert m.tmdb_get('/x') is None and len(calls) == 3
m.tmdb_failed_at -= m.TMDB_PAUSE_SECONDS
assert m.tmdb_get('/x') is None and len(calls) == 4
enter(client, 13)
assert "can't search right now" in client.get('/search?q=alien').text.replace('&#39;', "'")

# An empty or half-built Home page is never kept; a full one is
m.build_home_sections = real_home
m.fetch_popular_movies = lambda *a, **k: []
m.format_movie = lambda mv: mv
client.get('/')
assert 13 not in m.recommendations_cache
m._fetch_section = lambda *a: [movie]
client.get('/')
assert 13 not in m.recommendations_cache
m.tmdb_failed_at = 0
client.get('/')
assert 13 in m.recommendations_cache

# Reactions and ratings: made-up ids are refused, unknown movies are not saved as likes that count for nothing
m.get_movie_details = lambda imdb_id: {}
def rows():
    with m.sqlite3.connect(m.DB_PATH) as conn:
        return [conn.execute(f"SELECT COUNT(*) FROM {t} WHERE user_id = 13").fetchone()[0] for t in ('preferences', 'ratings', 'q_table_users')]
for bad in ('', 'x', 'tmdb_', 'tmdb_12a', 'tmdb_1\n', 'tmdb_\uff11', 'tt123', '../1', 'tmdb_1234567890'):
    assert [react('like', p, bad).status_code for p in ('/feedback', '/swipe')] == [400, 400], bad
    assert client.post('/rate', data={'imdb_id': bad, 'rating': '5'}).status_code == 400, bad
assert client.get('/movie/x').status_code == 404
assert react('like', movie='tmdb_404').status_code == 503
assert client.post('/rate', data={'imdb_id': 'tmdb_404', 'rating': '5'}).status_code == 302 and rows() == [0, 0, 0], rows()
assert react('like', movie='tmdb_31').status_code == 200 and rows() == [1, 0, 1]

# Favorites are the newest likes and 4-5 star ratings; an undone like and a low rating are not
enter(client, 14)
react('like', movie='tmdb_2'), react('like', movie='tmdb_31')
assert m.get_favorites(14) == ['tmdb_31', 'tmdb_2']
react('undo', movie='tmdb_31')
assert m.get_favorites(14) == ['tmdb_2']

# A favorite brings its own row. Rated movies never come back, on Home or in Discover, and no movie shows twice
enter(client, 15)
m.get_movie_details = lambda imdb_id: {'Title': 'T'}
client.post('/rate', data={'imdb_id': 'tmdb_31', 'rating': '5'})
client.post('/rate', data={'imdb_id': 'tmdb_2', 'rating': '1'})
assert m.get_favorites(15) == ['tmdb_31'] and m.get_seen_ids(15) == {'tmdb_31', 'tmdb_2'}
near = [{'id': n, 'title': str(n), 'poster': '/x.jpg', 'genre_ids': [878]} for n in (2, 31, *range(500, 520))]
m.tmdb_get = lambda path, **params: {'title': 'Fav', 'recommendations': {'results': near}} if path == '/movie/31' else None
m._fetch_section = lambda *a: []
with m.app.test_request_context('/'):
    m.session['user_id'] = 15
    sections = m.build_home_sections()
assert [(s['title'], len(s['movies'])) for s in sections] == [('Top picks for you', 17)], sections
assert {mv['id'] for s in sections for mv in s['movies']} <= set(range(500, 520))

# Home's order: your picks, what is like your favorites, trending, then genres. Everyone gets genre rows
near += [{'id': n, 'title': str(n), 'poster': '/x.jpg', 'genre_ids': [878]} for n in range(520, 530)]
fresh = iter(range(600, 999))
m._fetch_section = lambda *a: [{**movie, 'imdb_id': f'tmdb_{next(fresh)}'} for _ in range(4)]
def titles(user_id):
    m.recommendations_cache.clear()
    with m.app.test_request_context('/'):
        m.session['user_id'] = user_id
        return [s['title'] for s in m.build_home_sections()]
assert titles(15)[:4] == ['Top picks for you', 'Because you liked Fav', 'Trending this week', 'Popular in Sci-Fi'], titles(15)
assert titles(15) == titles(15) and 'Popular in Horror' not in titles(15)   # tmdb_2 is horror and got one star
new = titles(99)
assert new[0] == 'Trending this week' and new[-1] == 'Highest rated' and sum(t.startswith('Popular in') for t in new) == m.GENRE_ROWS, new
taste = [('Sci-Fi', 2), ('Drama', 1), *((g, 0) for g in m.GENRES[:5]), *((g, 0) for g in m.GENRES[12:]), ('Horror', -1)]
days = [m.pick_home_genres(taste, day) for day in range(20)]
assert all(d[:2] == ['Sci-Fi', 'Drama'] and 'Horror' not in d for d in days) and len({tuple(d) for d in days}) > 1

# My movies: the newest reaction per movie, newest first, only this user's, in pages that an undo can't make skip a movie
enter(client, 16)
assert 'No likes yet' in client.get('/my-movies').text
m.format_movie, m.get_movie_details = real_format, real_details
m.formatted_movie_cache.clear()
with m.sqlite3.connect(m.DB_PATH) as conn:
    conn.execute("DELETE FROM movie_cache")
for n in range(700, 730):
    m.format_movie({'imdb_id': f'tmdb_{n}', 'title': f'<Film {n}>', 'poster_path': '/x.jpg', 'genre_ids': [878], 'vote_average': 8, 'backdrop_path': '/b.jpg', 'overview': 'Plot'})
    react('like', movie=f'tmdb_{n}')
react('like', movie='tmdb_700'), react('dislike', movie='tmdb_701'), react('skip', '/swipe', 'tmdb_702')
client.post('/rate', data={'imdb_id': 'tmdb_703', 'rating': '4'}), client.post('/rate', data={'imdb_id': 'tmdb_703', 'rating': '1'})
def mine(url):
    page = client.get(url).text
    return [int(n) for n in m.re.findall(r'<a href="/movie/tmdb_(\d+)" class="card-link">', page)], page
m.tmdb_get = no_details
m.formatted_movie_cache.clear()   # as after a restart: everything still comes from the database, without TMDB
ids, page = mine('/my-movies')
assert ids == [700, *range(729, 706, -1)] and page.count('value="like" aria-pressed="true"') == 24 and '&lt;Film 700&gt;' in page and '<Film' not in page
assert m.formatted_movie_cache['tmdb_700']['overview'] == 'Plot' and m.formatted_movie_cache['tmdb_700']['backdrop'] == '/b.jpg'   # still complete for Home and Discover
older = m.re.search(r'/my-movies\?show=liked&amp;before=\d+', page)[0].replace('&amp;', '&')
react('undo', movie='tmdb_720')
assert mine(older)[0] == [706, 705, 704, 703] and 'Older titles' not in mine(older)[1]
ids, page = mine('/my-movies?show=passed')
assert ids == [701] and page.count('value="dislike" aria-pressed="true"') == 1 and page.count('aria-pressed="true"') == 1
ids, page = mine('/my-movies?show=rated')
assert ids == [703] and 'You gave it 1 star<' in page and 'class="react"' not in page
assert client.get('/my-movies?show=passed&before=1').location.endswith('/my-movies?show=passed')
assert mine('/my-movies?show=junk&before=junk')[0][0] == 700 and client.get('/my-movies').headers['Cache-Control'] == 'no-store'
assert m.app.test_client().get('/my-movies').location.endswith('/landing')
# A movie TMDB can't give is counted, not hidden, and the time limit stops slow lookups
enter(client, 17)
with m.sqlite3.connect(m.DB_PATH) as conn:
    conn.executemany("INSERT INTO preferences (user_id, imdb_id, action) VALUES (17, ?, 'like')", [('tmdb_801',), ('tmdb_802',)])
m.tmdb_get = lambda path, **params: {'title': 'No poster'} if path == '/movie/801' else None
ids, page = mine('/my-movies')
assert ids == [801] and "1 title didn't load" in page and 'src="/static/no-poster.svg"' in page
m.MY_MOVIES_SECONDS, m.tmdb_get = 0, no_details
ids, page = mine('/my-movies')
assert ids == [801] and "1 title didn't load" in page

# Series. TMDB numbers them apart from movies, so movie 5 and series 5 must never mix
enter(client, 18)
m._fetch_section, m.get_streaming_providers = real_section, real_providers
m.recommendations_cache.clear(), m.tmdb_cache.clear()
show = lambda n, *genres: {'id': n, 'name': f'Show {n}', 'first_air_date': '2021-05-01', 'poster_path': '/s.jpg', 'backdrop_path': '/b.jpg', 'genre_ids': list(genres), 'vote_average': 8, 'popularity': n}
film = lambda n: {'id': n, 'title': f'Movie {n}', 'release_date': '2020-01-01', 'poster_path': '/m.jpg', 'backdrop_path': '/b.jpg', 'genre_ids': [878], 'vote_average': 8, 'popularity': 50}
asked = {}
def tmdb(path, **params):
    asked.setdefault(path, []).append(params)
    if path.startswith('/search'):
        return {'results': [show(5, 10765, 18), show(6, 10765)] if path == '/search/tv' else [film(5)]}
    if path == '/tv/5':
        return {'name': 'Show 5', 'first_air_date': '2021-05-01', 'poster_path': '/s.jpg', 'number_of_seasons': 3, 'created_by': [{'name': 'Maker'}], 'genres': [{'name': 'Sci-Fi & Fantasy'}, {'name': 'Drama'}],
                'credits': {'cast': [{'name': 'Star'}]}, 'recommendations': {'results': [show(n, 10765) for n in range(900, 930)]}}
    if path == '/tv/5/aggregate_credits':
        return {'cast': [{'name': f'Person {n}', 'roles': [{'character': 'A'}, {'character': ''}, {'character': 'B'}]} for n in range(m.CAST_LIMIT + 1)]}
    if path == '/tv/5/watch/providers':
        return {'results': {'IN': {'link': 'x', 'flatrate': [{'provider_name': 'Showflix', 'logo_path': '/l.jpg'}]}}}
    if path.startswith(('/discover/tv', '/trending/tv', '/tv/top_rated')):
        start = 1000 + 100 * sum(map(len, asked.values()))
        few = params.get('with_genres') == 37 and params['page'] > 1   # a small genre has no later pages
        return {'results': [] if few else [show(1, 35, 10767), show(2, 10764), *(show(start + n, 35) for n in range(6))]}
m.tmdb_get = tmdb
assert m.genre_names([10765, 35]) == ['Comedy', 'Fantasy', 'Sci-Fi'] and m.genre_names([10764]) == [] and set(sum((ours for _, ours in m.TV_GENRES.values()), [])) <= set(m.GENRES)
page = client.get('/search?q=five').text
assert '"/movie/tmdb_5"' in page and '"/movie/tv_5"' in page and page.index('id="movies"') < page.index('id="series"')   # the better known first hit leads
m.tmdb_get = lambda path, **params: None if path == '/search/movie' else tmdb(path, **params)
page = client.get('/search?q=five').text
assert '"/movie/tv_5"' in page and 'Some results didn' in page and 'id="movies"' not in page
m.tmdb_get = tmdb
assert react('like', '/swipe', 'tv_5').status_code == 200 and react('dislike', movie='tmdb_5').status_code == 200 and react('like', movie='tv_x').status_code == 400
assert m.get_favorites(18, 'tv') == ['tv_5'] and m.get_favorites(18) == [] and m.get_seen_ids(18) == {'tv_5', 'tmdb_5'}
page = client.get('/movie/tv_5').text
assert all(t in page for t in ('Show 5', '2021', '3 seasons', 'Created by', 'Maker', 'Showflix', 'Sci-Fi, Fantasy, Drama')) and 'Directed by' not in page
page = client.get('/movie/tv_5/cast').text
assert '<span>A, B</span>' in page and page.count('<strong>') == m.CAST_LIMIT and f'The first {m.CAST_LIMIT} of {m.CAST_LIMIT + 1} people' in page
page = client.get('/my-movies').text
assert '"/movie/tv_5"' in page and '<span class="badge">Series</span>' in page and '"/movie/tmdb_5"' not in page
asked.clear()
page = client.get('/series').text
heads = m.re.findall(r'<h2[^>]*>([^<]+)</h2>', page)
assert heads[1:4] == ['Top picks for you', 'Because you liked Show 5', 'Trending this week'] and heads[-1] == 'Highest rated' and 'Popular in Sci-Fi &amp; Fantasy' in heads, heads
assert '/movie/tmdb_' not in page and not {'/movie/tv_1"', '/movie/tv_2"', '/movie/tv_5"'} & set(m.re.findall(r'/movie/tv_\d+"', page))   # no movies, talk shows, reality, or what was liked already
assert all(p['without_genres'] == '10763,10764,10766,10767' for p in asked['/discover/tv']) and set(m.recommendations_cache[18]) == {'series'}
with m.app.test_request_context('/'):
    m.session['user_id'] = 18
    m.recommendations_cache.clear()
    m.pick_home_genres, real_pick = lambda taste, day: ['Western'], m.pick_home_genres
    assert 'Popular in Western' in [s['title'] for s in m.build_home_sections('series')]
    m.pick_home_genres = real_pick

# Home: a row of series below the first row, and in the slideshow every second one is a series. Without a taste they are the trending ones
def tmdb_both(path, **params):
    if path in ('/movie/popular', '/trending/movie/week', '/discover/movie', '/movie/top_rated'):
        start = 5000 + 100 * params.get('with_genres', 0)
        return {'results': [film(start + n) for n in range(20)]}
    return tmdb(path, **params)
m.tmdb_get = tmdb_both
def home_rows(user_id):
    enter(client, user_id)
    m.recommendations_cache.clear(), m.tmdb_cache.clear()
    page = client.get('/').text
    rows = [(m.re.search(r'<h2[^>]*>([^<]+)', row)[1], set(m.re.findall(r'/movie/(tmdb|tv)_', row))) for row in page.split('<section class="row')[1:]]
    slides = m.re.findall(r'<h2><a href="/movie/(tmdb|tv)_', page)
    assert page.count('<span>Series</span>') == slides.count('tv')
    return slides, rows
slides, rows = home_rows(18)
assert slides == ['tmdb', 'tv', 'tmdb', 'tv', 'tmdb'] and rows[:2] == [('Top picks for you', {'tmdb'}), ('Series for you', {'tv'})], (slides, rows)
assert all(kinds == {'tmdb'} for title, kinds in rows if title != 'Series for you'), rows
slides, rows = home_rows(98)
assert slides == ['tmdb', 'tv', 'tmdb', 'tv', 'tmdb'] and rows[:2] == [('Trending this week', {'tmdb'}), ('Trending series', {'tv'})], (slides, rows)

# Movies: Home without its series, and with a row of what is new in cinemas, right below the top picks
def tmdb_cinema(path, **params):
    if 'region' not in params:
        return tmdb_both(path, **params)
    asked['cinema'] = params
    return {'results': [film(5001), *(film(7000 + n) for n in range(new_films))]}   # the top picks already have 5001
m.tmdb_get = tmdb_cinema
def movies_page(user_id):
    enter(client, user_id)
    m.recommendations_cache.clear(), m.tmdb_cache.clear()
    page = client.get('/movies').text
    ids = m.re.findall(r'<a href="/movie/(\w+)" class="card-link|<h2><a href="/movie/(\w+)', page)
    assert len(ids) == len(set(ids)) > 20
    return m.re.findall(r'<h2 id="row-\d+">([^<]+)', page), page
new_films = 4
for user_id in (18, 98):   # with and without a taste, no page shows raw template code
    enter(client, user_id)
    for url in ('/', '/movies', '/series', '/swipe', '/search', '/search?q=five', '/my-movies', '/my-movies?show=passed', '/my-movies?show=rated', '/movie/tv_5', '/movie/tv_5/cast'):
        page = client.get(url)
        assert page.status_code == 200 and '{{' not in page.text and '{%' not in page.text, (user_id, url)
assert 'Like a few movies and MovieFlix' in client.get('/').text and 'Like a few series and MovieFlix' in client.get('/series').text
assert movies_page(18)[0][:2] == ['Top picks for you', 'New in cinemas'] and 'New in cinemas' not in client.get('/').text
new_films = 3   # too few for a row
assert 'New in cinemas' not in movies_page(18)[1]
new_films = 9
assert movies_page(98)[0][:2] == ['New in cinemas', 'Trending this week'] and 'aria-label="New in cinemas"' in movies_page(98)[1]   # without a taste it leads, slideshow included
days = [(m.date.today() - m.date.fromisoformat(asked['cinema'][key])).days for key in ('release_date.lte', 'release_date.gte', 'primary_release_date.gte')]
assert days == [0, 60, 180] and asked['cinema']['region'] == 'IN'
m.tmdb_get = tmdb_both
m.recommendations_cache.clear(), m.tmdb_cache.clear()
page = client.get('/movies').text
assert '/movie/tmdb_' in page and '/movie/tv_' not in page and 'Trending series' not in page and page.count('<article class="pick') == 5
assert 'href="/swipe?show=movies">Discover more movies' in page and page.count('href="/movies" aria-current="page"') == 1 and '<title>Movies' in page

# The try-it cards on the landing page take turns too, and when one kind fails the other fills in
for get, kinds in ((tmdb_both, ['tmdb', 'tv'] * 3), (lambda path, **params: None if '/tv' in path else tmdb_both(path, **params), ['tmdb'] * 6)):
    m.tmdb_get = get
    m.tmdb_cache.clear(), m.landing_cache.update(movies=[], timestamp=0)
    assert [x['imdb_id'].split('_')[0] for x in m.get_landing_movies()] == kinds
m.tmdb_get = tmdb_both

# Discover: only movies, only series, or a mix that takes turns. The mode goes along with every swipe
m.fetch_popular_movies = real_popular
def dealt(url, **post):
    r = client.post(url, data=post) if post else client.get(url)
    cards = r.json['movies'] if post else m.json.loads(m.re.search(r'id="deck-movies">(.*?)</script>', r.text, m.re.S)[1])
    return ''.join('s' if m.is_series(x['imdb_id']) else 'm' for x in cards)
for user_id in (18, 98):   # with and without a taste
    enter(client, user_id)
    for _ in range(8):
        assert dealt('/swipe?show=movies') == 'mmmmm' and dealt('/swipe?show=series') == 'sssss' and dealt('/swipe') in ('msmsm', 'smsms')
    assert dealt('/swipe?show=series', imdb_id='tv_5', action='skip', shown='') == 'sssss'
page = client.get('/swipe?show=series').text
assert 'data-swipe-url="/swipe?show=series"' in page and page.count('aria-current="page">Series</a>') == 1 and 'aria-current="page">Mix</a>' in client.get('/swipe?show=junk').text
m.tmdb_get = lambda path, **params: None if '/tv' in path else tmdb_both(path, **params)
m.tmdb_cache.clear()
assert dealt('/swipe') == 'mmmmm' and "can't load Discover" in client.get('/swipe?show=series').text.replace('&#39;', "'")   # one kind failing leaves the other
enter(client, 15)

# Movie night. The smallest sets of services that serve everyone, or all but some
assert m.shared_services([]) == [()] and m.shared_services([{8, 119}, {119, 232}]) == [(119,), (8, 232)] and m.shared_services([{8}, {350}]) == [(8, 350)]
assert m.shared_services([{8}, {8}, {350}], missing=1) == [(8,)]
assert [m.listed(names) for names in (['Ana'], ['Ana', 'Ben'], ['Ana', 'Ben', 'Cy'])] == ['Ana', 'Ana and Ben', 'Ana, Ben and Cy']

# The group's order: on average they like Action more, but one of them doesn't, so Comedy leads. What someone has seen comes last
taste = lambda **scores: np.array([scores.get(g.replace('-', ''), 0) for g in m.GENRES] + [0, 0, 0], float)
films = [{**film(n), 'genre_ids': [genre], 'imdb_id': f'tmdb_{n}'} for n, genre in ((9001, 28), (9002, 35), (9003, 35))]
tastes = [taste(Action=5, Comedy=1), taste(Action=-.3)]
assert [f['id'] for f in m.rank_for_group(films, tastes[:1], set())] == [9001, 9002, 9003]
assert [f['id'] for f in m.rank_for_group(films, tastes, {'tmdb_9002'})] == [9003, 9001, 9002]
assert len(m.rank_for_group(films, [], set())) == 3   # nobody has a taste yet

# A whole evening. Films 8001-8004 are on Netflix (8) and Prime (119), up to 8012 on Netflix only, up to 8021 on Prime only, the rest nowhere
catalogue = {n: {8, 119} if n < 8005 else {8} if n < 8013 else {119} if n < 8022 else set() for n in range(8001, 8060)}
def tmdb_night(path, **params):
    asked.append((path, params))
    if path.endswith('/watch/providers'):
        if path == '/movie/8020/watch/providers':
            return None   # no answer for this one, so its card could name the wrong people
        return {'results': {'IN': {'flatrate': [{'provider_id': i} for i in catalogue[int(path.split('/')[2])]], 'rent': [{'provider_id': 350}]}}}
    wanted = {int(i) for i in params.get('with_watch_providers', '').split(',') if i}
    found = [film(n) for n, on in catalogue.items() if wanted <= on]
    return {'results': found[20 * (params['page'] - 1):20 * params['page']]}
asked, m.tmdb_get, m.get_landing_movies, real_landing = [], tmdb_night, lambda: [], m.get_landing_movies
m.tmdb_cache.clear()
with m.sqlite3.connect(m.DB_PATH) as conn:
    conn.execute("INSERT INTO users (id, username) VALUES (500, 'Older')")   # those who sign up below share no id with the users above
def person(name, invite=None):
    """A visitor who creates an account, after opening an invite if there is one. Returns their browser and where they landed."""
    browser = m.app.test_client()
    if invite:
        r = browser.get(invite)
        assert r.headers['Location'] == '/register' and 'Ana invited you to a movie night' in browser.get('/register').text
    return browser, browser.post('/register', data={'username': name, 'password': 'long enough'}).headers['Location']
ana, landed = person('Ana')
assert landed == '/'
code = ana.post('/movie-night', data={'service': ['8', '12345']}).headers['Location']   # an unknown service is dropped
assert m.re.fullmatch('/room/[0-9a-f]{12}', code)
assert ana.post(code + '/find').status_code == 302 and 'at least two people' in ana.get(code).text   # not alone
ben, landed = person('Ben', code)
assert landed == code and person('Zoe', '/room/' + code[6:])[1] == code   # back in the room after signing up, but nobody is in before they press Join
assert ben.get(code + '/state').status_code == 404 and 'name="service"' in ben.get(code).text
cy, dan = person('Cyd')[0], person('Dan')[0]
assert ben.post(code + '/join', data={'service': '119'}).headers['Location'] == code and cy.post(code + '/join').status_code == 302
ben.post(code + '/join'), ben.post(code + '/find'), ben.post(code + '/reset')   # joining twice, and what only the host may do, change nothing
state = lambda who: who.get(code + '/state').json
assert state(ana)['key'] == 'lobby-0' and state(ana)['status'] == '3 people are here' and [state(cy)['people'].count(x) for x in ('Netflix', 'Prime Video', 'No services picked', 'Remove')] == [1, 1, 1, 0]
assert state(ana)['people'].count('aria-label="Remove') == 2
ana.post(code + '/find')
assert state(ben)['key'] == 'vote-0' and state(ben)['status'] == '0 of 3 people are done'
ben.post('/movie-night', data={'service': '350'})   # ticking something else for another room leaves the labels of this one alone
cards = lambda who: m.json.loads(m.re.search(r'id="deck-movies">(.*?)</script>', who.get(code).text, m.re.S)[1])
dealt = cards(ana)
ids = [c['imdb_id'] for c in dealt]
assert ids == [c['imdb_id'] for c in cards(cy)] and len(set(ids)) == 10 and set(ids[:4]) == {f'tmdb_{n}' for n in range(8001, 8005)}, ids   # shared ones lead
assert dealt[0]['streams'] == ['Ana and Ben can stream this', 'Ana: Netflix, Ben: Prime Video']   # not "Everyone": nobody knows about Cy
for c in dealt[4:]:   # these only fill the list, and say who misses out
    on = catalogue[int(c['imdb_id'][5:])]
    assert c['streams'] == (["Ben can't stream this", 'Ana: Netflix'] if on == {8} else ["Ana can't stream this", 'Ben: Prime Video']), c['streams']
assert not any('Apple' in str(c['streams']) for c in dealt) and all(p['with_watch_providers'] for path, p in asked if path == '/discover/movie')
dan.post(code + '/join')   # too late, and he sees no films
assert dan.get(code + '/state').status_code == 404 and 'nobody can join right now' in dan.get(code).text and 'deck-movies' not in dan.get(code).text

def vote(who, imdb_id, action='like'):
    return who.post(code + '/vote', data={'imdb_id': imdb_id, 'action': action}).status_code
assert vote(dan, ids[0]) == vote(ana, 'tmdb_1') == vote(ana, ids[0], 'skip') == 409
assert vote(ana, ids[0]) == vote(ana, ids[0]) == vote(ana, ids[0], 'undo') == 200 and len(cards(ana)) == 10
for who, likes in ((ana, ids[2:4]), (ben, ids[3:5])):
    for imdb_id in ids:
        vote(who, imdb_id, 'like' if imdb_id in likes else 'dislike')
assert state(cy)['key'] == 'vote-0' and state(cy)['status'] == '2 of 3 people are done' and 'All done' in ana.get(code).text
for imdb_id in ids[:9]:
    vote(cy, imdb_id, 'dislike')
assert [c['imdb_id'] for c in cards(cy)] == ids[9:] and state(cy)['key'] == 'vote-0'
vote(cy, ids[9])
page = cy.get(code).text
assert state(cy)['key'] == 'winner-0' and "Tonight's film: 2 of 3 liked it" in page and f'<h1>Movie {ids[3][5:]}</h1>' in page, page
assert all(f'<li><strong>{line}</li>' in page.replace('&#39;', "'") for line in ('Ana:</strong> Netflix', 'Ben:</strong> Prime Video', "Cyd:</strong> didn't pick any services"))
assert vote(ana, ids[0]) == 409 and 'Start over' in ana.get(code).text and 'Start over' not in page
with m.sqlite3.connect(m.DB_PATH) as conn:   # votes stay in the room
    ana_id = conn.execute("SELECT id FROM users WHERE username = 'Ana'").fetchone()[0]
    assert ana_id == 501 and all(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id > 500").fetchone()[0] == 0 for table in ('preferences', 'q_table_users'))

# Start over never deals the same film again. A tie, and ending early, go to the film higher in the list; no like at all means no winner
ana.post(code + '/reset'), ben.post(code + '/services', data={'service': '119'})
assert state(ben)['key'] == 'lobby-10'
ana.post(code + '/find')
second = [c['imdb_id'] for c in cards(ana)]
assert len(second) == 10 and not set(ids) & set(second) and 'tmdb_8020' not in ids + second
vote(ben, second[6]), vote(cy, second[5]), ben.post(code + '/finish')
assert state(ben)['key'] == 'vote-10'   # only the host ends it
ana.post(code + '/finish')
assert f'<h1>Movie {second[5][5:]}</h1>' in ben.get(code).text and '1 of 3 liked it' in ben.get(code).text
ana.post(code + '/reset')
with m.sqlite3.connect(m.DB_PATH) as conn:
    conn.execute("DELETE FROM services")   # nobody ticks anything: any film will do, with no word about streaming
asked.clear()
ana.post(code + '/find')
third = cards(ana)
assert len(third) == 10 and all(c['streams'] == ['', ''] for c in third) and not any('watch_region' in p for _, p in asked)
assert not {c['imdb_id'] for c in third} & {*ids, *second} and 'on everyone' not in ana.get(code).text
ana.post(code + '/finish')
assert state(ana)['key'] == 'winner-20' and 'Nobody liked any of these' in ana.get(code).text

# Netflix here and Apple TV there share nothing: the closest films come, and the room says so. Films someone passed on stay out
ana.post(code + '/reset'), ana.post(code + '/services', data={'service': '8'}), ben.post(code + '/services', data={'service': '350'})
with m.sqlite3.connect(m.DB_PATH) as conn:
    conn.execute("UPDATE rooms SET past = '[]'")
    conn.execute("INSERT INTO preferences (user_id, imdb_id, action) VALUES (?, 'tmdb_8001', 'dislike'), (?, 'tmdb_8003', 'dislike'), (?, 'tmdb_8002', 'like')", (ana_id, ana_id, ana_id))
ana.post(code + '/find')
closest = cards(ben)
assert len(closest) == 10 and closest[0]['streams'] == ["Ben can't stream this", 'Ana: Netflix'] and 'We found no film on everyone' in ben.get(code).text
assert not {'tmdb_8001', 'tmdb_8003'} & {c['imdb_id'] for c in closest} and closest[-1]['imdb_id'] == 'tmdb_8002'   # one she liked before only fills up

# The host can remove someone, which may end the vote. TMDB being down leaves the room as it was
for c in closest:
    vote(ana, c['imdb_id']), vote(cy, c['imdb_id'])
cy.post(code + '/leave', data={'who': ana_id})   # not by a guest
with m.sqlite3.connect(m.DB_PATH) as conn:
    ben_id = conn.execute("SELECT id FROM users WHERE username = 'Ben'").fetchone()[0]
assert state(ana)['key'] == 'vote-0' and ana.post(code + '/leave', data={'who': ben_id}).headers['Location'] == code
assert ben.get(code + '/state').status_code == 404 and state(ana)['key'] == 'winner-0' and '2 of 2 liked it' in ana.get(code).text
ana.post(code + '/reset')
m.tmdb_cache.clear()
m.tmdb_get = lambda path, **params: None
ana.post(code + '/find')
assert state(ana)['key'] == 'lobby-10' and 'find films right now' in ana.get(code).text
m.tmdb_get = tmdb_night

# Some older accounts have an email address as username. Nobody ever sees it, from the invite to the winner, and two people may share a short name
m.tmdb_cache.clear()
mails = ['mia.r99@mail.example', 'mia77@mail.example']
with m.sqlite3.connect(m.DB_PATH) as conn:
    conn.executemany("INSERT INTO users (username, password) VALUES (?, ?)", [(name, m.generate_password_hash('long enough')) for name in mails])
mia, other, visitor = m.app.test_client(), m.app.test_client(), m.app.test_client()
for browser, name in zip((mia, other), mails):
    assert browser.post('/login', data={'username': name, 'password': 'long enough'}).status_code == 302
ana_code, code = code, mia.post('/movie-night', data={'service': '8'}).headers['Location']
visitor.get(code)
seen = [visitor.get('/register').text, other.get(code).text]
assert 'mia invited you to a movie night' in seen[0] and 'movie night</h1>' in seen[1]
other.post(code + '/join', data={'service': '350'})
seen += [b.get(path).text for b in (mia, other) for path in (code, code + '/state', '/movie-night')]
mia.post(code + '/find')
assert cards(other)[0]['streams'] == ["mia can't stream this", 'mia: Netflix']
seen += [other.get(code).text, other.get(code + '/state').text]
vote(other, cards(other)[0]['imdb_id']), mia.post(code + '/finish')
seen += [other.get(code).text, mia.get(code).text]
assert '1 of 2 liked it' in seen[-1] and not any(part in page for page in seen for part in ('mail.example', 'r99', 'mia77'))
assert [m.shown_name(n) for n in ('Ana_1', 'old user!', '42@mail.example', 'zoë.b@mail.example')] == ['Ana_1', 'old user!', 'A friend', 'zoë']
mia.post(code + '/leave')
code = ana_code

# At most ten people, five rooms per host, no raw template code. A room closes with its host or after a week
for n in range(9):
    person(f'Guest{n}')[0].post(code + '/join')
assert state(ana)['status'] == '10 people are here' and 'This room is full' in dan.get(code).text
for url in (code, '/movie-night'):
    for who in (ana, cy, dan):
        assert '{{' not in who.get(url).text and '{%' not in who.get(url).text
assert [ana.post('/movie-night').headers.get('Location', '')[:6] for _ in range(5)] == ['/room/'] * 4 + [''] and ana.get('/movie-night').text.count("Ana's movie night") == 5
cy.post(code + '/leave')
assert cy.get(code + '/state').status_code == 404 and state(ana)['status'] == '9 people are here'
ana.post(code + '/leave')
assert ana.get(code).status_code == 404 and 'This room is closed' in dan.get(code).text and ana.post(code + '/nonsense').status_code == 404
with m.sqlite3.connect(m.DB_PATH) as conn:
    conn.execute("UPDATE rooms SET created = created - ?", (m.ROOM_LIFE,))
assert "movie night</strong>" not in ana.get('/movie-night').text and ana.post('/movie-night').status_code == 302
with m.sqlite3.connect(m.DB_PATH) as conn:
    assert [conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in ('rooms', 'room_members', 'room_votes')] == [1, 1, 0]   # the one she just opened
m.get_landing_movies = real_landing

# Lists are asked for once an hour. When TMDB is down an old list is used, and a failure is never remembered
asked = []
m.tmdb_get = lambda path, **params: asked.append(params) or (None if len(asked) == 2 else {'results': len(asked)})
m.tmdb_cache.clear()
assert m.tmdb_cached('/x', page=1) == m.tmdb_cached('/x', page=1) == {'results': 1} and len(asked) == 1
m.tmdb_cache = {key: (answer, when - 3601) for key, (answer, when) in m.tmdb_cache.items()}
assert m.tmdb_cached('/x', page=1) == {'results': 1} and m.tmdb_cached('/x', page=1) == {'results': 3} and len(asked) == 3
excluded = []
m.get_swipe_movies = lambda exclude, show: excluded.extend(exclude) or []
client.get('/swipe')
assert {'tmdb_2', 'tmdb_31'} <= set(excluded)

# Every response, errors included, refuses to be framed by another site
for r in (client.get('/search'), client.get('/nope'), client.post('/logout', headers={'Sec-Fetch-Site': 'cross-site'})):
    assert r.headers['X-Frame-Options'] == 'DENY' and "frame-ancestors 'none'" in r.headers['Content-Security-Policy'], r.status_code
    assert r.headers['X-Content-Type-Options'] == 'nosniff' and r.headers['Referrer-Policy'] == 'same-origin'

# Personal pages are not marked publicly cacheable
with m.app.test_request_context('/'):
    m.app.preprocess_request()
    assert 'public' not in m.add_cache_headers(Response('x')).headers.get('Cache-Control', '')

# An unexpected error shows our own page, not the server's
m.app.config['PROPAGATE_EXCEPTIONS'] = False
def boom():
    raise RuntimeError('boom')
m.get_landing_movies = boom
r = m.app.test_client().get('/landing')
assert r.status_code == 500 and 'Something went wrong' in r.text

print("ok")
