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

# Personal pages are not marked publicly cacheable
with m.app.test_request_context('/'):
    m.app.preprocess_request()
    assert 'public' not in m.add_cache_headers(Response('x')).headers.get('Cache-Control', '')

print("ok")
