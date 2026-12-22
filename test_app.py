"""Self-check for scoring and per-user isolation. Run: python test_app.py (no network needed)."""
import os, tempfile
import numpy as np
from flask import Response

import app as m

m.DB_PATH = os.path.join(tempfile.mkdtemp(), "test.db")
m.init_db()
m.app.config['TESTING'] = True

# Genre vector: TMDB's "Science Fiction" must count as our "Sci-Fi"
vec = m.get_movie_vector({'imdbID': 'tmdb_1', 'Genre': 'Science Fiction, Action'})
assert vec[m.GENRES.index('Sci-Fi')] == 1 and vec[m.GENRES.index('Action')] == 1, vec

# Q updates are per user and read back from the DB
m.movie_vectors['tmdb_2'] = np.eye(m.VECTOR_LEN)[m.GENRES.index('Horror')]
m.update_q(1, 'tmdb_2', 1)
m.update_q(1, 'tmdb_2', 1)
m.update_q(2, 'tmdb_2', -1)
assert m.load_user_q_values(1)[0][m.GENRES.index('Horror')] == 2
assert m.load_user_q_values(2)[0][m.GENRES.index('Horror')] == -1
assert m.load_user_q_values(3) == []

client = m.app.test_client()

# Logged-out writes are refused
assert client.post('/feedback', data={'imdb_id': 'tmdb_2', 'action': 'like'}).status_code == 302
with m.sqlite3.connect(m.DB_PATH) as conn:
    assert conn.execute("SELECT COUNT(*) FROM preferences").fetchone()[0] == 0

# Feedback is saved under the logged-in user
with client.session_transaction() as s:
    s['user_id'] = 7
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
with client.session_transaction() as s:
    s['user_id'] = 8
for action, expected in [('like', 1), ('like', 1), ('dislike', -1), ('undo', 0), ('undo', 0)]:
    assert react(action).json == {'success': True}
    assert horror(8) == expected, (action, horror(8))
assert react('junk').status_code == 400 and react('undo', '/swipe').status_code == 400

# Discover saves the swipe and never sends back a card the browser already holds
m._fetch_section = lambda path, params, limit, exclude_ids: []
m.fetch_popular_movies = lambda limit=10, exclude_imdb_ids=None: [
    {'imdb_id': i} for i in ('tmdb_2', 'tmdb_3', 'tmdb_4') if i not in exclude_imdb_ids]
r = client.post('/swipe', data={'imdb_id': 'tmdb_2', 'action': 'like', 'shown': 'tmdb_2,tmdb_3'})
assert r.json == {'success': True, 'movies': [{'imdb_id': 'tmdb_4'}]} and horror(8) == 1, r.json

# A changed rating replaces the old one, and the movie page remembers it
m.movie_cache['tmdb_2'] = {'Title': 'Test', 'Runtime': 136, 'imdbRating': 8.268, 'Language': 'en'}
m.get_streaming_providers = lambda *a, **k: []
with client.session_transaction() as s:
    s['user_id'] = 9
client.post('/rate', data={'imdb_id': 'tmdb_2', 'rating': '5'})
client.post('/rate', data={'imdb_id': 'tmdb_2', 'rating': '4'})
assert horror(9) == 0.5, horror(9)
page = client.get('/movie/tmdb_2').text
assert 'value="4" selected' in page and '2 h 16 min' in page and '8.3' in page and '8.268' not in page
assert [m.format_runtime(x) for x in (45, 60, 136)] == ['45 min', '1 h', '2 h 16 min']

# List results carry genre ids, not names
fmt = m.format_movie({'imdb_id': 'tmdb_5', 'title': 'T', 'poster_path': '/x.jpg', 'genre_ids': [878, 28], 'vote_average': 7.583})
assert fmt['genres'] == ['Action', 'Sci-Fi'] and fmt['rating'] == '7.6', fmt

# Unknown pages and movies are real 404s, for visitors too
m.get_movie_details = lambda imdb_id: {}
assert client.get('/movie/tmdb_0').status_code == 404
r = m.app.test_client().get('/nope')
assert r.status_code == 404 and 'Sign in' in r.text and 'Log out' not in r.text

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
    conn.execute("UPDATE login_attempts SET at = at - ?", (m.LOGIN_LOCK_SECONDS,))
assert auth('/login', 'Newbie_1', 'long enough').status_code == 302

# Personal pages are not marked publicly cacheable
with m.app.test_request_context('/'):
    m.app.preprocess_request()
    assert 'public' not in m.add_cache_headers(Response('x')).headers.get('Cache-Control', '')

print("ok")
