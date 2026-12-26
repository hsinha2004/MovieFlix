from flask import Flask, render_template, request, redirect, url_for, jsonify, make_response, session, flash
import json
import logging
import numpy as np
import random
import re
import sqlite3
import requests
import secrets
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from urllib.parse import urlsplit

http_session = requests.Session()
retries = Retry(total=1, status_forcelist=[500, 502, 503, 504])
http_session.mount('https://', HTTPAdapter(max_retries=retries))
http_session.headers.update({'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})

from functools import lru_cache
from itertools import combinations, product, zip_longest
from datetime import date, datetime, timedelta
import time

import os
from dotenv import load_dotenv

basedir = os.path.abspath(os.path.dirname(__file__))
env_path = os.path.join(basedir, '.env')
load_dotenv(env_path)

app = Flask(__name__)
app.secret_key = os.environ["FLASK_SECRET_KEY"]  # no fallback: a public default lets anyone forge logins
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 86400
app.config['TEMPLATES_AUTO_RELOAD'] = False
# Changes with every edit, so browsers never keep an old app.css or app.js after an update
app.jinja_env.globals['asset_version'] = int(max(f.stat().st_mtime for f in os.scandir(app.static_folder)))
app.config['SESSION_COOKIE_SECURE'] = True  # browsers still accept it on http://127.0.0.1
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['PERMANENT_SESSION_LIFETIME'] = LOGIN_SECONDS = 30 * 86400  # signed in for 30 days, also after the browser closes
app.config['SESSION_REFRESH_EACH_REQUEST'] = False  # one cookie per login, not one per page
app.config['MAX_CONTENT_LENGTH'] = 100_000  # bytes. Our forms hold a few hundred, and nobody uploads files

@app.after_request
def add_cache_headers(response):
    response.headers['Strict-Transport-Security'] = 'max-age=31536000'  # never fall back to plain HTTP
    response.headers['X-Frame-Options'] = 'DENY'  # no site may show ours in a frame and trick clicks
    response.headers['Content-Security-Policy'] = "frame-ancestors 'none'"
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'same-origin'
    if response.status_code >= 400:
        return response
    if request.path.startswith('/static/'):
        response.headers['Cache-Control'] = 'public, max-age=86400'
    response.headers['X-Response-Time'] = f"{time.time() - request.start_time:.4f}s"
    return response

@app.before_request
def before_request():
    request.start_time = time.time()

@app.before_request
def block_cross_site_posts():
    """Refuse forms sent by other websites. Browsers set these two headers themselves, so a page can't fake them."""
    if request.method != 'POST':
        return
    site, origin = request.headers.get('Sec-Fetch-Site'), request.headers.get('Origin')
    if site:
        allowed = site in ('same-origin', 'none')
    else:  # older browser; no Origin either means it isn't a browser
        allowed = not origin or urlsplit(origin).netloc == request.host
    if not allowed:
        return render_template('error.html', title="That request came from another site",
                               message="Nothing was changed. Open MovieFlix and try again from there."), 403

@app.before_request
def drop_ended_login():
    """A login ends here too, not only in the browser: after Sign out or a new password, a copy of its cookie opens nothing."""
    if request.endpoint == 'static' or 'user_id' not in session:
        return
    with sqlite3.connect(DB_PATH) as conn:
        if not conn.execute("SELECT 1 FROM logins WHERE token = ? AND user_id = ? AND at > ?",
                            (session.get('login'), session['user_id'], int(time.time()) - LOGIN_SECONDS)).fetchone():
            session.clear()

class HideKeyFormatter(logging.Formatter):
    """TMDB takes the key in the URL, so its errors quote it. Hides it in every log line, tracebacks included."""
    def format(self, record):
        text = super().format(record)
        return text.replace(TMDB_API_KEY, '[key hidden]') if TMDB_API_KEY else text

logging.basicConfig(level=logging.INFO)
for handler in logging.getLogger().handlers:
    handler.setFormatter(HideKeyFormatter(logging.BASIC_FORMAT))
logger = logging.getLogger(__name__)
logging.getLogger('urllib3').setLevel(logging.WARNING)

GENRES = ["Action", "Adventure", "Animation", "Comedy", "Crime",
          "Drama", "Fantasy", "Horror", "Mystery", "Romance",
          "Sci-Fi", "Thriller",
          "Documentary", "Family", "History", "Music", "War", "Western"]  # new ones go last: init_db() lengthens saved tastes
DB_PATH = os.path.join(basedir, "movieflix.db")
CURRENT_YEAR = datetime.now().year
MIN_RATING = 6.0

TMDB_API_KEY = os.environ.get("TMDB_API_KEY")
TMDB_BASE_URL = "https://api.themoviedb.org/3"
TMDB_PAUSE_SECONDS = 30
tmdb_failures = 0   # in a row
tmdb_failed_at = 0

def tmdb_get(path, **params):
    """JSON from TMDB, or None. One failed call is a hiccup; after two in a row, calls fail at once for 30 s instead of each hanging the page."""
    global tmdb_failures, tmdb_failed_at
    if not TMDB_API_KEY or (tmdb_failures > 1 and time.time() - tmdb_failed_at < TMDB_PAUSE_SECONDS):
        return None
    try:
        resp = http_session.get(f"{TMDB_BASE_URL}{path}", params={'api_key': TMDB_API_KEY, **params}, timeout=(1, 3) if tmdb_failures else (2, 5))
        tmdb_failures = 0
        if resp.status_code == 200:
            return resp.json()
        logger.error(f"TMDB {path} returned {resp.status_code}")
    except requests.RequestException as e:
        tmdb_failures += 1
        tmdb_failed_at = time.time()
        logger.error(f"TMDB is not answering: {e}")
    return None

tmdb_cache = {}  # (path, params) -> (answer, when)

def tmdb_cached(path, **params):
    """tmdb_get, remembered for an hour, as these lists are the same for every visitor. An old answer beats none."""
    key = (path, *sorted(params.items()))
    answer, when = tmdb_cache.get(key, (None, 0))
    if time.time() - when > 3600:
        fresh = tmdb_get(path, **params)
        if not fresh:
            return answer
        if len(tmdb_cache) >= 200:
            tmdb_cache.clear()
        tmdb_cache[key] = (fresh, time.time())
        return fresh
    return answer

TMDB_IMAGE_URL = "https://image.tmdb.org/t/p/w342"

movie_vectors = {}
movie_cache = {}
GENRE_ALIASES = {"Science Fiction": "Sci-Fi"}  # TMDB name -> our name

def is_series(imdb_id):
    """TMDB numbers movies and series apart, so ours start with 'tmdb_' and 'tv_'. Everything else about them is stored alike."""
    return (imdb_id or '').startswith('tv_')

def tmdb_path(imdb_id):
    """'/movie/603' or '/tv/1399'. TMDB takes IMDb ids here too."""
    return f"/tv/{imdb_id.removeprefix('tv_')}" if is_series(imdb_id) else f"/movie/{imdb_id.removeprefix('tmdb_')}"

def adopt(m):
    """Give an item of a TMDB list our id, and a series the field names of a movie. Returns the id."""
    if 'name' in m:  # only series have a name, movies have a title
        m.update(title=m['name'], release_date=m.get('first_air_date') or '')
    m['imdb_id'] = m['imdbID'] = f"{'tv' if 'name' in m else 'tmdb'}_{m['id']}"
    return m['imdb_id']

@lru_cache(maxsize=1000)
def get_movie_vector_from_genres(genres_tuple):
    genres = [GENRE_ALIASES.get(g, g) for g in genres_tuple]
    return np.array([1 if g in genres else 0 for g in GENRES])

def get_movie_vector(movie):
    imdb_id = movie.get('imdb_id') or movie.get('imdbID')
    if imdb_id and imdb_id in movie_vectors:
        return movie_vectors[imdb_id]

    # Fetch full movie details if we only have the ID
    if imdb_id and not {'genres', 'Genre', 'genre_ids'} & movie.keys():
        full_movie = get_movie_details(imdb_id)
        if not full_movie:
            return np.zeros(VECTOR_LEN)  # not remembered: TMDB may answer next time
        movie.update(full_movie)

    if not movie:
        return np.zeros(len(GENRES) + 3)

    genres = []
    if 'genres' in movie:
        genres_data = movie.get('genres', [])
        if isinstance(genres_data, str):
            genres = [g.strip() for g in genres_data.split(',') if g.strip()]
        elif isinstance(genres_data, list):
            genres = [genre.get('name', '') if isinstance(genre, dict) else str(genre) for genre in genres_data]
    elif 'Genre' in movie:
        genre_str = movie.get('Genre', '')
        if genre_str and isinstance(genre_str, str):
            genres = [g.strip() for g in genre_str.split(',') if g.strip()]
    elif 'genre_ids' in movie:  # TMDB lists send ids, not names
        genres = genre_names(movie['genre_ids'])

    genre_vector = get_movie_vector_from_genres(tuple(genres)) if genres else np.zeros(len(GENRES))

    rating = 0
    if 'imdbRating' in movie and movie['imdbRating'] != 'N/A':
        try:
            rating = float(movie['imdbRating']) / 10.0
        except (ValueError, TypeError):
            pass
    elif 'vote_average' in movie:
        try:
            rating = float(movie['vote_average']) / 10.0
        except (ValueError, TypeError):
            pass

    year = 0
    year_str = movie.get('Year') or (movie.get('release_date', '').split('-')[0] if movie.get('release_date') else 'N/A')
    if year_str != 'N/A':
        try:
            year = (int(year_str) - 1900) / (CURRENT_YEAR - 1900)
        except (ValueError, TypeError):
            pass

    director = 0
    # Optimization: Director affinity is removed from precomputation to save 2.5 mins load time


    vector = np.concatenate([genre_vector, [rating, year, director]])
    if imdb_id:
        movie_vectors[imdb_id] = vector
    return vector

def get_movie_details(imdb_id):
    if imdb_id in movie_cache and movie_cache[imdb_id]:
        return movie_cache[imdb_id]

    # Try DB cache first
    saved = {}
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.execute("SELECT details, timestamp FROM movie_cache WHERE imdb_id = ?", (imdb_id,))
            row = cursor.fetchone()
            if row:
                saved = json.loads(row[0])
                if 'Cast' in saved:  # rows saved before the cast was stored are fetched again
                    movie_cache[imdb_id] = saved
                    return saved
    except Exception as e:
        logger.error(f"Error retrieving movie details from DB cache: {e}")

    try:
        path = tmdb_path(imdb_id)
        if imdb_id.startswith('tt'):
            found = tmdb_get(f"/find/{imdb_id}", external_source='imdb_id')
            path = found and found.get('movie_results') and f"/movie/{found['movie_results'][0]['id']}"

        if path:
            details = tmdb_get(path, append_to_response='credits')
            if details:
                credits = details.get('credits') or {}
                names = lambda people: ', '.join(p['name'] for p in people[:5]) or 'N/A'
                # Safe extraction of potentially null fields
                release_date = details.get('release_date') or details.get('first_air_date') or ''
                year = release_date.split('-')[0] if release_date else 'N/A'

                genres = [ours for g in details.get('genres') or [] for ours in TV_GENRES.get(g['name'], (0, [g['name']]))[1]]
                genre_str = ', '.join(dict.fromkeys(genres)) or 'N/A'
                makers = details.get('created_by') or [] if is_series(imdb_id) else [p for p in credits.get('crew', []) if p.get('job') == 'Director']

                formatted_movie = {
                    'Title': details.get('title') or details.get('name') or 'Unknown',
                    'Poster': details.get('poster_path') or 'N/A',
                    'Backdrop': details.get('backdrop_path') or '',
                    'imdbRating': details.get('vote_average') or 'N/A',
                    'Year': year,
                    'Runtime': details.get('runtime') or 'N/A',
                    'Seasons': details.get('number_of_seasons') or 0,
                    'Plot': details.get('overview') or 'N/A',
                    'Genre': genre_str,
                    'Director': names(makers),
                    'Cast': names(credits.get('cast', [])),
                    'Writer': 'N/A',
                    'Language': details.get('original_language') or 'N/A',
                    'Awards': 'N/A'
                }
                movie_cache[imdb_id] = formatted_movie
                try:
                    with sqlite3.connect(DB_PATH) as conn:
                        current_time = int(datetime.now().timestamp())
                        conn.execute("INSERT OR REPLACE INTO movie_cache (imdb_id, details, timestamp) VALUES (?, ?, ?)",
                                    (imdb_id, json.dumps(formatted_movie), current_time))
                except Exception as e:
                    logger.error(f"Error caching TMDB data in DB: {e}")
                return formatted_movie
    except Exception as e:
        logger.error(f"Failed to fetch movie {imdb_id} from TMDB: {e}")
    return saved  # an older row still beats an error page while TMDB is down

def get_streaming_providers(title, imdb_id=None):
    """Get real streaming providers from TMDB watch/providers API."""
    try:
        tmdb_id = None
        if imdb_id and not imdb_id.startswith('tt'):
            tmdb_id = tmdb_path(imdb_id).split('/')[-1]
        
        if not tmdb_id and imdb_id:
            results = (tmdb_get(f"/find/{imdb_id}", external_source='imdb_id') or {}).get('movie_results')
            if results:
                tmdb_id = results[0]['id']
        
        if not tmdb_id:
            # Search by title as fallback
            results = (tmdb_get("/search/movie", query=title) or {}).get('results')
            if results:
                tmdb_id = results[0]['id']
        
        if tmdb_id:
            found = tmdb_get(f"/{'tv' if is_series(imdb_id) else 'movie'}/{tmdb_id}/watch/providers")
            if found:
                data = found.get('results', {})
                # Check IN (India) and US regions
                providers = []
                for region in ['IN', 'US']:
                    region_data = data.get(region, {})
                    for provider_type in ['flatrate', 'free', 'ads']:
                        for p in region_data.get(provider_type, []):
                            name = p.get('provider_name', '')
                            if name and name not in providers:
                                providers.append(name)
                    if providers:
                        break
                return providers[:5]
    except Exception as e:
        logger.debug(f"Could not fetch streaming providers for {title}: {e}")
    return []

formatted_movie_cache = {}

def format_movie(movie):
    if not movie or not isinstance(movie, dict):
        return None

    imdb_id = movie.get('imdbID') or movie.get('imdb_id')
    if imdb_id and imdb_id in formatted_movie_cache:
        return formatted_movie_cache[imdb_id]

    title = movie.get('Title') or movie.get('title')
    if not imdb_id or not title:
        logger.error(f"Missing critical movie data: {movie}")
        return None

    try:
        poster_path = movie.get('Poster') or movie.get('poster_path', 'N/A')
        genres = []
        if 'genres' in movie:
            genres_data = movie.get('genres', [])
            if isinstance(genres_data, str):
                genres = [g.strip() for g in genres_data.split(',') if g.strip()]
            elif isinstance(genres_data, list):
                genres = [genre.get('name', '') if isinstance(genre, dict) else str(genre) for genre in genres_data]
        elif 'Genre' in movie:
            genre_str = movie.get('Genre', '')
            if genre_str and isinstance(genre_str, str):
                genres = [g.strip() for g in genre_str.split(',') if g.strip()]
        elif 'genre_ids' in movie:  # TMDB lists send ids, not names
            genres = genre_names(movie['genre_ids'])
        genres = [GENRE_ALIASES.get(g, g) for g in genres]

        if poster_path != 'N/A' and not poster_path.startswith(('http://', 'https://')):
            if poster_path.startswith('/'):
                poster_path = "https://image.tmdb.org/t/p/w342" + poster_path
            else:
                poster_path = "https://image.tmdb.org/t/p/w342/" + poster_path

        # Extract rating directly from movie data - avoid API call
        rating_val = 'N/A'
        if 'imdbRating' in movie and movie['imdbRating'] != 'N/A':
            try:
                rating_val = f"{float(movie['imdbRating']):.1f}"
            except (ValueError, TypeError):
                pass
        elif 'vote_average' in movie and movie['vote_average']:
            try:
                rating_val = f"{float(movie['vote_average']):.1f}"
            except (ValueError, TypeError):
                pass

        formatted = {
            'title': title,
            'imdb_id': imdb_id,
            'poster': poster_path,
            'rating': rating_val,
            'year': movie.get('Year') or (movie.get('release_date', '').split('-')[0] if movie.get('release_date') else 'N/A'),
            'streaming': [],
            'genres': genres,
            'backdrop': movie.get('backdrop_path') or '',
            'overview': movie.get('overview') or ''
        }

        # Only call API if poster is truly missing - rating already extracted above
        if formatted['poster'] == 'N/A':
            details = get_movie_details(imdb_id)
            if details and 'Poster' in details and details['Poster'] != 'N/A':
                poster = details['Poster']
                if poster and not poster.startswith(('http://', 'https://')):
                    if poster.startswith('/'):
                        poster = "https://image.tmdb.org/t/p/w342" + poster
                    else:
                        poster = "https://image.tmdb.org/t/p/w342/" + poster
                formatted['poster'] = poster
            if details and formatted['rating'] == 'N/A':
                if 'imdbRating' in details and details['imdbRating'] != 'N/A':
                    try:
                        formatted['rating'] = f"{float(details['imdbRating']):.1f}"
                    except (ValueError, TypeError):
                        pass

        # Streaming providers are fetched on-demand on the movie details page only
        # to avoid slow API calls during home page rendering

        formatted_movie_cache[imdb_id] = formatted
        if 'genre_ids' in movie:
            get_movie_vector(movie)  # remembered, so liking this movie needs no TMDB call
        return formatted
    except Exception as e:
        logger.error(f"Error in format_movie for {imdb_id}: {e}")
        return None

VECTOR_LEN = len(GENRES) + 3

def load_user_q_values(user_id):
    """All stored Q-vectors for one user. Read from the DB so every worker process agrees."""
    rows = []
    try:
        with sqlite3.connect(DB_PATH) as conn:
            for (values,) in conn.execute("SELECT q_values FROM q_table_users WHERE user_id = ?", (user_id,)):
                q = np.array(json.loads(values))
                if q.shape == (VECTOR_LEN,):
                    rows.append(q)
    except Exception as e:
        logger.error(f"Error loading Q-values for user {user_id}: {e}")
    return rows

def save_taste(user_id, imdb_id):
    """Store what this movie says about the user: its vector times +1 for a like or -1 for a pass, plus -1 to +1 for its stars."""
    vector = get_movie_vector({'imdbID': imdb_id})
    with sqlite3.connect(DB_PATH) as conn:
        action = conn.execute("SELECT action FROM preferences WHERE user_id = ? AND imdb_id = ?", (user_id, imdb_id)).fetchone()
        reward = {'like': 1, 'dislike': -1}.get(action and action[0], 0) + ((get_user_rating(user_id, imdb_id) or 3) - 3) / 2
        conn.execute("DELETE FROM q_table_users WHERE user_id = ? AND imdb_id = ?", (user_id, imdb_id))
        if reward:
            conn.execute("INSERT INTO q_table_users (user_id, imdb_id, q_values) VALUES (?, ?, ?)",
                         (user_id, imdb_id, json.dumps((vector * reward).tolist())))

MOVIE_ID = re.compile(r'tt[0-9]{7,9}|(tmdb|tv)_[0-9]{1,9}')

def movie_id_error(imdb_id):
    """None when a reaction to this movie can be saved, else an error response. Unknown genres would save a like that counts for nothing."""
    if not MOVIE_ID.fullmatch(imdb_id or ''):
        return jsonify({'success': False, 'error': 'Invalid movie id'}), 400
    if imdb_id not in movie_vectors and not get_movie_details(imdb_id):
        return jsonify({'success': False, 'error': "We can't load that movie right now"}), 503
    return None

def keep_card(conn, imdb_id):
    """Save a title that was on screen, so showing it again needs no TMDB call. No 'Cast', so the movie page still fetches the rest."""
    if card := formatted_movie_cache.get(imdb_id):
        conn.execute("INSERT OR IGNORE INTO movie_cache (imdb_id, details, timestamp) VALUES (?, ?, ?)", (imdb_id, json.dumps(
            {'Title': card['title'], 'Poster': card['poster'], 'Backdrop': card['backdrop'], 'imdbRating': card['rating'],
             'Year': card['year'], 'Plot': card['overview'], 'Genre': ', '.join(card['genres'])}), int(time.time())))

def set_reaction(user_id, imdb_id, action):
    """Save 'like', 'dislike' or 'skip', or 'undo' to remove it. Replaces earlier reactions, so repeats never count twice."""
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM preferences WHERE user_id = ? AND imdb_id = ?", (user_id, imdb_id))
        if action != 'undo':
            conn.execute("INSERT INTO preferences (user_id, imdb_id, action) VALUES (?, ?, ?)", (user_id, imdb_id, action))
            keep_card(conn, imdb_id)  # for My list
    save_taste(user_id, imdb_id)
    recommendations_cache.pop(user_id, None)

def fetch_popular_movies(limit=10, exclude_imdb_ids=None):
    exclude_imdb_ids = set(exclude_imdb_ids or ())
    all_movies = []
    try:
        # Randomize pages to get different popular movies
        data = tmdb_cached("/discover/movie", **{'sort_by': 'popularity.desc', 'vote_count.gte': 500, 'page': random.randint(1, 10)})
        if data:
            tmdb_movies = data.get('results', [])
            for movie in tmdb_movies:
                imdb_id = movie.get('imdb_id', f"tmdb_{movie['id']}")
                if imdb_id in exclude_imdb_ids:
                    continue
                rating = movie.get('vote_average', 'N/A')
                try:
                    if rating != 'N/A' and float(rating) < MIN_RATING:
                        continue
                except (ValueError, TypeError):
                    continue
                movie['imdbID'] = imdb_id
                movie['imdb_id'] = imdb_id
                all_movies.append(movie)
    except Exception as e:
        logger.error(f"Error fetching popular movies from TMDB: {e}")

    random.shuffle(all_movies)
    formatted_movies = []
    for movie in all_movies:
        if len(formatted_movies) >= limit:
            break
        try:
            formatted = format_movie(movie)
            if formatted and formatted.get('poster') != 'N/A':
                formatted_movies.append(formatted)
        except Exception as e:
            logger.error(f"Error formatting movie {movie.get('imdb_id')}: {str(e)}")

    return formatted_movies[:limit]

recommendations_cache = {}  # user_id -> {'home', 'movies' or 'series': {'sections', 'timestamp'}}
RECOMMENDATIONS_CACHE_DURATION = 600  # 10 min cache
SLIDES = 5  # in the slideshow on Home and Series, taken from the first row. On Home every second one is a series

def get_seen_ids(user_id, skipped=False):
    """Movies this user liked, passed on or rated: never suggested again. Skipped ones only stay out of Discover."""
    with sqlite3.connect(DB_PATH) as conn:
        return {row[0] for row in conn.execute("""SELECT imdb_id FROM preferences WHERE user_id = ? AND (? OR action IS NOT 'skip')
                                                  UNION SELECT imdb_id FROM ratings WHERE user_id = ?""", (user_id, skipped, user_id))}

def get_favorites(user_id, kind='movie', count=2):
    """The newest movies, or series, this user liked or gave 4 or 5 stars. Every reaction rewrites its row, so rowid is their order."""
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute("SELECT imdb_id, q_values FROM q_table_users WHERE user_id = ? ORDER BY rowid DESC", (user_id,))
        return [imdb_id for imdb_id, values in rows if is_series(imdb_id) == (kind == 'tv') and sum(json.loads(values)) > .25][:count]  # an undone like leaves about 0

def _score_candidates(candidates, genre_preference):
    # Genres only: disliking a few well-rated films must not count against every well-rated film.
    # Scaled to at most 1 per genre, so the boosts below keep their weight however much someone has rated.
    taste = genre_preference[:len(GENRES)]
    taste = taste / max(1, np.abs(taste).max())
    scored = []
    for movie in candidates:
        try:
            imdb_id = movie.get('imdb_id') or movie.get('imdbID')
            movie_vec = get_movie_vector(movie)
            score = float(np.dot(movie_vec[:len(GENRES)], taste))

            # Boost recent movies (Netflix-style: favor recent content)
            year_str = movie.get('year', '') or movie.get('release_date', '')[:4] if movie.get('release_date') else ''
            try:
                year = int(str(year_str)[:4])
                if year >= 2024:
                    score += 0.5  # Strong boost for very recent
                elif year >= 2020:
                    score += 0.25  # Moderate boost
                elif year >= 2015:
                    score += 0.1
            except (ValueError, TypeError):
                pass

            # Boost highly rated movies
            rating = movie.get('rating', '') or movie.get('vote_average', 0)
            try:
                r = float(rating)
                if r >= 8.0:
                    score += 0.2
                elif r >= 7.0:
                    score += 0.1
            except (ValueError, TypeError):
                pass

            scored.append((score, movie))
        except Exception as e:
            logger.error(f"Error scoring movie {movie.get('imdb_id')}: {e}")
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored

def _get_genre_preference():
    """Compute genre preference vector from Q-table. Returns None if no valid data."""
    valid = load_user_q_values(session.get('user_id', 1))
    return np.sum(valid, axis=0) if valid else None

def get_taste(kind='movie'):
    """The logged-in user's score per genre, strongest first. With 'tv' per TMDB genre for series, which adds up the genres of ours it stands for."""
    pref = _get_genre_preference()
    scores = dict(zip(GENRES, pref[:len(GENRES)].tolist() if pref is not None else [0] * len(GENRES)))
    if kind == 'tv':
        scores = {name: sum(scores[g] for g in ours) for name, (_, ours) in TV_GENRES.items()}
    return sorted(scores.items(), key=lambda x: -x[1])

def match_reason(genres, taste):
    """Up to two of the movie's genres this user likes, as 'Sci-Fi and Action'. Empty when none match."""
    names = {GENRE_ALIASES.get(g, g) for g in genres}
    return ' and '.join([g for g, score in taste if score > 0 and g in names][:2])

GENRE_IDS = {"Action": 28, "Adventure": 12, "Animation": 16, "Comedy": 35, "Crime": 80, "Drama": 18, "Fantasy": 14, "Horror": 27, "Mystery": 9648, "Romance": 10749, "Sci-Fi": 878, "Thriller": 53,
             "Documentary": 99, "Family": 10751, "History": 36, "Music": 10402, "War": 10752, "Western": 37}
# Series have wider genres at TMDB: its name -> its id and the genres of ours it stands for. There is no Horror, Romance or Thriller among them
TV_GENRES = {"Action & Adventure": (10759, ["Action", "Adventure"]), "Sci-Fi & Fantasy": (10765, ["Sci-Fi", "Fantasy"]),
             "War & Politics": (10768, ["War"]), "Kids": (10762, ["Family"]),
             **{g: (GENRE_IDS[g], [g]) for g in ("Animation", "Comedy", "Crime", "Documentary", "Drama", "Family", "Mystery", "Western")}}
NOT_STORIES = {10763, 10764, 10766, 10767}  # news, reality, soaps and talk shows: daily programmes that crowd out everything else

def genre_names(ids):
    """Our names for the genre ids in a TMDB list, of movies or series."""
    return [g for g in GENRES if GENRE_IDS[g] in ids or any(tv_id in ids and g in ours for tv_id, ours in TV_GENRES.values())]

def _stories(found):
    """What our rows may show of a TMDB list. A title without a genre of ours stays out too: liking it would teach nothing."""
    return [m for m in found if genre_names(m['genre_ids']) and not NOT_STORIES.intersection(m['genre_ids'])]

def _take_movies(found, limit, exclude_ids):
    """Up to `limit` movies of a TMDB list, ready to show. Skips excluded ids and adds the taken ones to exclude_ids."""
    results = []
    for m in found:
        imdb_id = adopt(m)
        if imdb_id in exclude_ids: continue
        fmt = format_movie(m)
        if fmt and fmt.get('poster') != 'N/A':
            results.append(fmt)
            exclude_ids.add(imdb_id)
        if len(results) >= limit: break
    return results

def _take_turns(*lists):
    """The first of each list, then the second of each, and so on."""
    return [m for turn in zip_longest(*lists) for m in turn if m]

def _fetch_section(path, params, limit, exclude_ids):
    """Fetch a TMDB list, skipping excluded ids; adds shown ids to exclude_ids."""
    try:
        return _take_movies(_stories((tmdb_cached(path, **params) or {}).get('results', [])), limit, exclude_ids)
    except Exception as e:
        logger.error(f"TMDB {path} failed: {e}")
        return []

def popular(kind):
    """Path and filters for what is popular at TMDB, movies or series."""
    return f'/discover/{kind}', {'sort_by': 'popularity.desc', 'vote_count.gte': 100, **({'without_genres': ','.join(map(str, sorted(NOT_STORIES)))} if kind == 'tv' else {})}

def _fetch_genre_section(genre_name, page, limit, exclude_ids, kind='movie'):
    path, params = popular(kind)
    genre_id = TV_GENRES[genre_name][0] if kind == 'tv' else GENRE_IDS[genre_name]
    return _fetch_section(path, {**params, 'with_genres': genre_id, 'page': page}, limit, exclude_ids)

def _fetch_cinema_section(limit, exclude_ids):
    """Out in Indian cinemas in the last 60 days, like 'Where to watch' looks at India first. TMDB's own now_playing list also has
    films that are not out yet and old ones shown again, hence the first release anywhere at most 180 days ago."""
    ago = lambda days: (date.today() - timedelta(days=days)).isoformat()
    return _fetch_section('/discover/movie', {'region': 'IN', 'with_release_type': '2|3', 'release_date.gte': ago(60), 'release_date.lte': ago(0),
                          'primary_release_date.gte': ago(180), 'sort_by': 'popularity.desc', 'vote_count.gte': 10, 'page': 1}, limit, exclude_ids)

GENRE_ROWS = 8

def pick_home_genres(taste, day):
    """The genres to show on Home: liked ones first, then others that change daily. Never one the user dislikes."""
    others = random.Random(day).sample(taste, len(taste))
    return [g for g, score in sorted(others, key=lambda x: -x[1]) if score >= 0][:GENRE_ROWS]

def _top_picks(user_id, kind, genre_pref, limit, exclude_ids):
    """What TMDB recommends next to this user's newest favorites, plus what is popular now, ranked by their taste.
    Also returns those recommendations per favorite, as (its title, titles like it)."""
    similar = []
    for favorite in get_favorites(user_id, kind):
        found = tmdb_cached(tmdb_path(favorite), append_to_response='recommendations')
        if found:
            similar.append((found.get('title') or found['name'], _stories(found['recommendations']['results'])))
    path, params = popular('tv') if kind == 'tv' else ('/movie/popular', {})
    pool = {}
    for m in sum((movies for _, movies in similar), (tmdb_cached(path, **params, page=1) or {}).get('results', [])):
        pool[adopt(m)] = m
    return _take_movies([m for _, m in _score_candidates(pool.values(), genre_pref)], limit, exclude_ids), similar

def build_home_sections(show='home'):
    """The rows of Home, or of the pages 'movies' and 'series'. All follow the same taste."""
    kind = 'tv' if show == 'series' else 'movie'
    user_id = session.get('user_id', 1)
    try:
        current_time = int(datetime.now().timestamp())
        cached = recommendations_cache.get(user_id, {}).get(show)
        if cached and current_time - cached['timestamp'] < RECOMMENDATIONS_CACHE_DURATION:
            return cached['sections']

        all_shown_ids = get_seen_ids(user_id)
        genre_pref = _get_genre_preference()
        sections, similar = [], []

        if genre_pref is not None:
            for_you, similar = _top_picks(user_id, kind, genre_pref, 12 + SLIDES, all_shown_ids)
            if for_you:
                sections.append({'title': 'Top picks for you', 'movies': for_you, 'personal': True})

        if show == 'movies':
            cinema = _fetch_cinema_section(12, all_shown_ids)
            if len(cinema) >= 4:
                sections.append({'title': 'New in cinemas', 'movies': cinema})

        for title, movies in similar:
            because = _take_movies(movies, 12, all_shown_ids)
            if len(because) >= 4:
                sections.append({'title': f'Because you liked {title}', 'movies': because})

        trending = _fetch_section(f'/trending/{kind}/week', {'page': 1}, 12, all_shown_ids)
        if trending:
            sections.append({'title': 'Trending this week', 'movies': trending})

        day = date.today().toordinal()  # the same rows all day, so Back finds them where they were
        for genre in pick_home_genres(get_taste(kind), day):
            for page in (day % 10 + 1, 1):  # small genres, such as Western series, have only two pages
                genre_movies = _fetch_genre_section(genre, page, 12, all_shown_ids, kind)
                if len(genre_movies) >= 4:
                    sections.append({'title': f'Popular in {genre}', 'movies': genre_movies})
                    break

        top_rated = _fetch_section(f'/{kind}/top_rated', {'page': 1}, 12, all_shown_ids)
        if top_rated:
            sections.append({'title': 'Highest rated', 'movies': top_rated})

        if show == 'home':  # its one row of series, right below its first row
            if genre_pref is not None:
                series_row = {'title': 'Series for you', 'movies': _top_picks(user_id, 'tv', genre_pref, 12 + SLIDES, all_shown_ids)[0], 'personal': True}
            else:
                series_row = {'title': 'Trending series', 'movies': _fetch_section('/trending/tv/week', {'page': 1}, 12 + SLIDES, all_shown_ids)}
            if series_row['movies']:
                sections.insert(1, {**series_row, 'series': True})

        if not sections and kind == 'movie':
            others = fetch_popular_movies(20)
            if others: sections.append({'title': 'Popular movies', 'movies': others})

        if sections and tmdb_failed_at < current_time - TMDB_PAUSE_SECONDS:  # never keep an empty or half-built page
            recommendations_cache.setdefault(user_id, {})[show] = {'sections': sections, 'timestamp': current_time}
        return sections
    except Exception as e:
        logger.error(f"Error building home sections: {e}")
        others = fetch_popular_movies(20) if kind == 'movie' else []
        return [{'title': 'Popular movies', 'movies': others}] if others else []

def check_and_add_timestamp_column():
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.execute("PRAGMA table_info(movie_cache)")
            columns = [row[1] for row in cursor.fetchall()]
            if 'timestamp' not in columns:
                logger.info("Adding timestamp column to movie_cache table")
                conn.execute("ALTER TABLE movie_cache ADD COLUMN timestamp INTEGER DEFAULT 0")
                conn.commit()
                current_time = int(datetime.now().timestamp())
                conn.execute("UPDATE movie_cache SET timestamp = ?", (current_time,))
                conn.commit()
    except Exception as e:
        logger.error(f"Error checking or adding timestamp column: {e}")

def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS users
                        (id INTEGER PRIMARY KEY,
                         username TEXT UNIQUE,
                         password TEXT)''')
        conn.execute('''CREATE TABLE IF NOT EXISTS preferences
                        (id INTEGER PRIMARY KEY,
                         user_id INTEGER,
                         imdb_id TEXT,
                         action TEXT)''')
        try:
            conn.execute("ALTER TABLE preferences ADD COLUMN user_id INTEGER DEFAULT 1")
        except: pass
        conn.execute('''CREATE TABLE IF NOT EXISTS q_table_users (user_id INTEGER, imdb_id TEXT, q_values TEXT, PRIMARY KEY(user_id, imdb_id))''')
        conn.execute('''CREATE TABLE IF NOT EXISTS movie_cache
                        (imdb_id TEXT PRIMARY KEY,
                         details TEXT,
                         timestamp INTEGER)''')
        conn.execute('''CREATE TABLE IF NOT EXISTS ratings
                        (id INTEGER PRIMARY KEY,
                         user_id TEXT,
                         imdb_id TEXT,
                         rating INTEGER)''')
        conn.execute('CREATE TABLE IF NOT EXISTS attempts (username TEXT COLLATE NOCASE, ip TEXT, at INTEGER)')
        conn.execute('CREATE TABLE IF NOT EXISTS logins (token TEXT PRIMARY KEY, user_id INTEGER, at INTEGER)')
        # Movie night. films: what the room votes on, NULL before that. past: films of earlier rounds. winner: NULL until the votes are in
        conn.execute('CREATE TABLE IF NOT EXISTS services (user_id INTEGER PRIMARY KEY, ids TEXT)')
        conn.execute("CREATE TABLE IF NOT EXISTS rooms (code TEXT PRIMARY KEY, host INTEGER, films TEXT, past TEXT DEFAULT '[]', winner TEXT, created INTEGER)")
        conn.execute('CREATE TABLE IF NOT EXISTS room_members (code TEXT, user_id INTEGER, PRIMARY KEY (code, user_id))')
        conn.execute('CREATE TABLE IF NOT EXISTS room_votes (code TEXT, user_id INTEGER, imdb_id TEXT, liked INTEGER, PRIMARY KEY (code, user_id, imdb_id))')
        # Tastes saved before a genre was added get a 0 for it. Without this they no longer fit and would be ignored
        for rowid, values in conn.execute("SELECT rowid, q_values FROM q_table_users").fetchall():
            q = json.loads(values)
            if 3 < len(q) < VECTOR_LEN:
                conn.execute("UPDATE q_table_users SET q_values = ? WHERE rowid = ?",
                             (json.dumps(q[:-3] + [0] * (VECTOR_LEN - len(q)) + q[-3:]), rowid))
        conn.commit()

    check_and_add_timestamp_column()

    with sqlite3.connect(DB_PATH) as conn:
        conn.execute('CREATE INDEX IF NOT EXISTS idx_preferences_imdb_id ON preferences(imdb_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_movie_cache_timestamp ON movie_cache(timestamp)')
        conn.execute('DROP TABLE IF EXISTS search_cache')  # was never read
        conn.commit()

    try:
        current_time = int(datetime.now().timestamp())
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("DELETE FROM movie_cache WHERE timestamp < ?", (current_time - 2592000,))
            conn.commit()
    except Exception as e:
        logger.error(f"Error cleaning up cache: {e}")

    logger.info("Database initialized.")


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('landing'))
        return f(*args, **kwargs)
    return decorated_function

@app.template_filter('runtime')
def format_runtime(minutes):
    hours, mins = divmod(int(minutes), 60)
    return ' '.join(part for part in (f"{hours} h" if hours else '', f"{mins} min" if mins else '') if part)

@app.errorhandler(404)
def page_not_found(e):
    return render_template('error.html', title="We couldn't find that page",
                           message="The address may be wrong or the page may have moved."), 404

@app.errorhandler(500)
def server_error(e):
    return render_template('error.html', title="Something went wrong", message="Try again in a few minutes."), 500

landing_cache = {'movies': [], 'timestamp': 0}
app.jinja_env.globals['landing_cache'] = landing_cache  # the sign-in pages show one of its stills

def get_landing_movies():
    """This week's trending movies and series for the try-it cards. Refreshed hourly; an empty result is never kept."""
    if time.time() - landing_cache['timestamp'] > 3600:
        movies = _take_turns(*(_fetch_section(f'/trending/{kind}/week', {'page': 1}, 6, set()) for kind in ('movie', 'tv')))[:6]
        if movies:
            landing_cache.update(movies=movies, timestamp=time.time())
    return landing_cache['movies']

@app.route('/landing')
def landing():
    if 'user_id' in session:
        return redirect(url_for('home'))
    movies = get_landing_movies()
    # Start the empty bars with the genres these cards will move
    genres = sorted(GENRES, key=lambda g: -sum(g in m['genres'] for m in movies))
    return render_template('landing.html', movies=movies, taste=[(g, 0) for g in genres])

MAX_LOGIN_ATTEMPTS = 5    # for one username from one address: a stranger's wrong guesses never lock the owner out
MAX_ADDRESS_ATTEMPTS = 50   # for all usernames from one address, new accounts included. A whole class may share one
MAX_NAME_ATTEMPTS = 50      # for one username from all addresses
LOGIN_LOCK_SECONDS = 15 * 60
NO_PASSWORD = generate_password_hash(secrets.token_hex())

def visitor_address():
    """PythonAnywhere's proxy puts the visitor's address in this header, over anything they send themselves."""
    # shortcut: a host whose proxy passes the header on unchecked lets visitors make one up; then read what that host documents
    return request.headers.get('X-Real-IP') or request.remote_addr

def claim_attempt(username=None):
    """Use up one try to sign in, or without a username to sign up; False after too many. One INSERT, so parallel tries can't slip past."""
    now = int(time.time())
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM attempts WHERE at <= ?", (now - LOGIN_LOCK_SECONDS,))
        return conn.execute("""INSERT INTO attempts (username, ip, at) SELECT :name, :ip, :now
                               WHERE (SELECT COUNT(*) FROM attempts WHERE username = :name AND ip = :ip) < :both
                               AND (SELECT COUNT(*) FROM attempts WHERE ip = :ip) < :address
                               AND (SELECT COUNT(*) FROM attempts WHERE username = :name) < :each""",
                            {'name': username and username.strip()[:64], 'ip': visitor_address(), 'now': now, 'both': MAX_LOGIN_ATTEMPTS,
                             'address': MAX_ADDRESS_ATTEMPTS, 'each': MAX_NAME_ATTEMPTS}).rowcount == 1

def too_many_attempts(page):
    flash('Too many tries. Wait 15 minutes, then try again.', 'error')
    return render_template(page), 429

def sign_in(user_id, username):
    """Start a login on this device, then go Home, or to the room whose link brought this visitor here."""
    token, now = secrets.token_hex(16), int(time.time())
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM attempts WHERE username = ? AND ip = ?", (username.strip()[:64], visitor_address()))
        conn.execute("DELETE FROM logins WHERE at <= ?", (now - LOGIN_SECONDS,))
        conn.execute("INSERT INTO logins (token, user_id, at) VALUES (?, ?, ?)", (token, user_id, now))
    session.permanent = True
    session.update(user_id=user_id, username=username, login=token)
    code = session.pop('invited', None)
    return redirect(url_for('room', code=code) if code and get_room(code) else url_for('home'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    if 'user_id' in session:
        return redirect(url_for('home'))
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        if not claim_attempt(username):
            return too_many_attempts('login.html')
        with sqlite3.connect(DB_PATH) as conn:
            # Exact match first: older accounts may differ only by case
            user = conn.execute("""SELECT id, password, username FROM users WHERE username COLLATE NOCASE IN (?, ?)
                                   ORDER BY username = ? DESC LIMIT 1""", (username, username.strip(), username)).fetchone()
        # An unknown name is checked too, or its quicker answer would tell that nobody has it
        if check_password_hash(user[1] if user else NO_PASSWORD, password) and user:
            return sign_in(user[0], user[2])
        flash('Invalid username or password.', 'error')
    return render_template('login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if 'user_id' in session:
        return redirect(url_for('home'))
    if request.method == 'POST':
        username = request.form['username'].strip()
        password = request.form['password']
        if not re.fullmatch(r'[A-Za-z0-9_]{3,30}', username):
            flash('Use 3 to 30 letters, numbers or underscores for the username.', 'error')
        elif len(password) < 8:
            flash('Use at least 8 characters for the password.', 'error')
        elif not claim_attempt():
            return too_many_attempts('register.html')
        else:
            with sqlite3.connect(DB_PATH) as conn:
                created = conn.execute("""INSERT INTO users (username, password) SELECT ?, ?
                                          WHERE NOT EXISTS (SELECT 1 FROM users WHERE username = ? COLLATE NOCASE)""",
                                       (username, generate_password_hash(password), username))
            if created.rowcount == 1:
                return sign_in(created.lastrowid, username)
            flash("That username is taken. Choose another, or sign in if it's yours.", 'error')
    return render_template('register.html')

@app.route('/logout', methods=['POST'])
def logout():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM logins WHERE token = ?", (session.get('login'),))
    session.clear()
    return redirect(url_for('landing'))

@app.route('/password', methods=['GET', 'POST'])
@login_required
def password():
    """Change the password. Ends every login of this account, so it also throws out whoever got in with the old one."""
    if request.method == 'POST':
        user_id, username, new = session['user_id'], session['username'], request.form['new_password']
        if len(new) < 8:
            flash('Use at least 8 characters for the new password.', 'error')
        elif not claim_attempt(username):
            return too_many_attempts('password.html')
        else:
            with sqlite3.connect(DB_PATH) as conn:
                right = check_password_hash(conn.execute("SELECT password FROM users WHERE id = ?", (user_id,)).fetchone()[0], request.form['password'])
                if right:
                    conn.execute("UPDATE users SET password = ? WHERE id = ?", (generate_password_hash(new), user_id))
                    conn.execute("DELETE FROM logins WHERE user_id = ?", (user_id,))
            if right:
                flash('Your password is changed. Your other devices are signed out.', 'success')
                return sign_in(user_id, username)
            flash("That isn't your current password.", 'error')
    return render_template('password.html')

@app.route('/')
@login_required
def home(show='home'):
    """Home, and with 'movies' or 'series' the same page for one kind only."""
    start_time = datetime.now()
    sections = build_home_sections(show)
    elapsed = (datetime.now() - start_time).total_seconds()
    logger.info(f"Page {show} built in {elapsed:.2f}s with {len(sections)} sections")
    taste = get_taste()
    picks = []
    if sections:
        rows = [sections[0], *(s for s in sections[1:] if s.get('series'))]
        picks = _take_turns(*([m for m in s['movies'] if m['backdrop']] for s in rows))[:SLIDES] or sections[0]['movies'][:1]
        sections = [{**s, 'movies': [m for m in s['movies'] if m not in picks]} for s in sections]
    response = make_response(render_template('recommendations.html', show=show, sections=sections, taste=taste, match_reason=match_reason,
                                             slides=[(m, match_reason(m['genres'], taste)) for m in picks]))
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response

@app.route('/movies')
def movies():
    return home('movies')

@app.route('/series')
def series():
    return home('series')

def get_swipe_movies(exclusion_list, show='mix', count=5):
    """Up to `count` titles to judge next. Several at once, so quick swipes always have a card waiting."""
    if show == 'mix':  # taking turns. The browser often needs only the first one, so which kind starts is random
        return _take_turns(*(get_swipe_movies(exclusion_list, one, count) for one in random.sample(['movies', 'series'], 2)))[:count]

    kind = 'tv' if show == 'series' else 'movie'
    top_genres = [g for g, score in get_taste(kind)[:2] if score > 0]
    candidates = []

    # 75% chance for personalized recommendation, 25% for random popular titles
    if top_genres and random.random() < 0.75:
        genre = random.choice(top_genres)
        candidates = (_fetch_genre_section(genre, random.randint(1, 10), 20, exclusion_list, kind)
                      or _fetch_genre_section(genre, 1, 20, exclusion_list, kind))  # small genres have few pages

    # Fallback or 25% random branch
    if not candidates and kind == 'tv':
        path, params = popular('tv')
        candidates = _fetch_section(path, {**params, 'page': random.randint(1, 10)}, 20, exclusion_list)
    elif not candidates:
        candidates = fetch_popular_movies(limit=20, exclude_imdb_ids=exclusion_list)

    return random.sample(candidates, min(count, len(candidates)))

SWIPE_MODES = ('mix', 'movies', 'series')

@app.route('/swipe', methods=['GET', 'POST'])
@login_required
def swipe():
    user_id = session['user_id']
    show = request.args.get('show')
    if show not in SWIPE_MODES:
        show = 'mix'
    try:
        if request.method == 'POST':
            imdb_id = request.form.get('imdb_id')
            action = request.form.get('action')
            if action not in ('like', 'dislike', 'skip'):
                return jsonify({'success': False, 'error': 'Missing or invalid parameters'}), 400
            if error := movie_id_error(imdb_id):
                return error
            set_reaction(user_id, imdb_id, action)

        # 'shown' = cards the browser already holds, some not judged yet
        movies = get_swipe_movies(get_seen_ids(user_id, skipped=True) | set(request.form.get('shown', '').split(',')), show)
    except sqlite3.Error as e:
        logger.error(f"Database error in swipe: {e}")
        if request.method == 'POST':
            return jsonify({'success': False, 'error': 'Database error'}), 500
        return render_template('error.html', title="We couldn't load Discover",
                               message="Try again in a few minutes."), 500

    if request.method == 'POST':
        return jsonify({'success': True, 'movies': movies})
    return render_template('swipe.html', movies=movies, taste=get_taste(), show=show, modes=SWIPE_MODES)

@app.route('/feedback', methods=['POST'])
@login_required
def feedback():
    imdb_id = request.form.get('imdb_id')
    action = request.form.get('action')
    if action not in ('like', 'dislike', 'undo'):
        return jsonify({'success': False, 'error': 'Missing or invalid parameters'}), 400
    if error := movie_id_error(imdb_id):
        return error

    try:
        set_reaction(session['user_id'], imdb_id, action)
    except sqlite3.Error as e:
        logger.error(f"Database error in feedback: {e}")
        return jsonify({'success': False, 'error': 'Database error'}), 500

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({'success': True})
    return redirect(url_for('home'))

def get_user_rating(user_id, imdb_id):
    """The user's latest 1-5 rating for a movie, or None."""
    with sqlite3.connect(DB_PATH) as conn:
        row = conn.execute("SELECT rating FROM ratings WHERE user_id = ? AND imdb_id = ? ORDER BY id DESC LIMIT 1",
                           (user_id, imdb_id)).fetchone()
    return row[0] if row else None

@app.route('/rate', methods=['POST'])
@login_required
def rate_movie():
    user_id = session['user_id']
    imdb_id = request.form.get('imdb_id')
    rating = request.form.get('rating')

    error = movie_id_error(imdb_id)
    if error and error[1] == 400:
        return error
    back = url_for('movie_details', imdb_id=imdb_id)
    if error:
        flash("We couldn't save your rating. Try again in a few minutes.", "error")
        return redirect(back)
    if not rating:
        flash("Choose a rating first.", "error")
        return redirect(back)

    try:
        rating = int(rating)
        if rating < 1 or rating > 5:
            flash("Choose a rating from 1 to 5 stars.", "error")
            return redirect(back)

        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("INSERT INTO ratings (user_id, imdb_id, rating) VALUES (?, ?, ?)",
                         (user_id, imdb_id, rating))
            conn.commit()

        save_taste(user_id, imdb_id)
        recommendations_cache.pop(user_id, None)

        flash("Rating saved.", "success")
        return redirect(back)
    except (ValueError, sqlite3.Error) as e:
        logger.error(f"Error saving rating: {e}")
        flash("We couldn't save your rating. Try again.", "error")
        return redirect(back)

@app.route('/search')
@login_required
def search():
    keyword = request.args.get('q', '')
    if not keyword.strip():
        return render_template('search_results.html', keyword='', groups=[])

    try:
        # Asked for apart: in TMDB's mixed list one kind can push the other out. The group with the better known first hit comes first
        groups, failed = [], False
        for name, kind in (('Movies', 'movie'), ('Series', 'tv')):
            found = tmdb_get(f"/search/{kind}", query=keyword, page=1)
            failed = failed or found is None
            movies = _take_movies((found or {}).get('results', []), 20, set())
            if movies:
                groups.append((found['results'][0].get('popularity', 0), name, movies))
        groups.sort(key=lambda group: -group[0])
        return render_template('search_results.html', keyword=keyword, groups=groups, failed=failed)
    except Exception as e:
        logger.error(f"Error in search route: {e}")
        return render_template('error.html', title="We couldn't run that search", message="Try again in a few minutes."), 500

MY_MOVIES_PAGE = 24
MY_MOVIES_SECONDS = 5

def get_cards(imdb_ids):
    """These movies, ready to show. Asks TMDB only for those never saved, and only for 5 s: the rest come on the next visit."""
    with sqlite3.connect(DB_PATH) as conn:
        saved = dict(conn.execute(f"SELECT imdb_id, details FROM movie_cache WHERE imdb_id IN ({','.join('?' * len(imdb_ids))})", imdb_ids))
    cards, started = [], time.time()
    for imdb_id in imdb_ids:
        card = formatted_movie_cache.get(imdb_id)
        if not card:
            details = json.loads(saved[imdb_id]) if imdb_id in saved else time.time() - started < MY_MOVIES_SECONDS and get_movie_details(imdb_id)
            card = details and format_movie({**details, 'imdb_id': imdb_id, 'backdrop_path': details.get('Backdrop'),
                                             'overview': '' if details.get('Plot') == 'N/A' else details.get('Plot')})
        if card:
            cards.append(card)
    return cards

@app.route('/my-movies')
@login_required
def my_movies():
    """What this user liked, passed on or rated, newest first, to look back or change their mind."""
    newest = "SELECT MAX(id), imdb_id, {} FROM {} WHERE user_id = ? GROUP BY imdb_id ORDER BY 1 DESC"  # SQLite takes the other columns from the MAX row
    with sqlite3.connect(DB_PATH) as conn:
        reactions = conn.execute(newest.format('action', 'preferences'), (session['user_id'],)).fetchall()
        rated = conn.execute(newest.format('rating', 'ratings'), (session['user_id'],)).fetchall()
    lists = {'liked': [r for r in reactions if r[2] == 'like'], 'passed': [r for r in reactions if r[2] == 'dislike'], 'rated': rated}
    show = request.args.get('show')
    if show not in lists:
        show = 'liked'
    before = request.args.get('before', type=int)  # an id, not a page number: undoing a few likes never makes the next page skip movies
    rows = [r for r in lists[show] if not before or r[0] < before]
    if before and not rows:
        return redirect(url_for('my_movies', show=show))
    page = rows[:MY_MOVIES_PAGE]
    movies = get_cards([r[1] for r in page])
    response = make_response(render_template('my_movies.html', show=show, counts={name: len(found) for name, found in lists.items()},
                                             movies=movies, missing=len(page) - len(movies), mine={r[1]: r[2] for r in page},
                                             older=page[-1][0] if len(rows) > len(page) else None))
    response.headers['Cache-Control'] = 'no-store'  # Back must not light a heart that was just undone
    return response

@app.route('/movie/<imdb_id>')
@login_required
def movie_details(imdb_id):
    try:
        details = get_movie_details(imdb_id) if MOVIE_ID.fullmatch(imdb_id) else None
        if not details:
            return render_template('error.html', title="We couldn't find that movie",
                                   message="The link may be wrong, or our movie source may be busy. Try searching for the title."), 404

        if (details.get('Poster') or '').startswith('/'):
            details['Poster'] = TMDB_IMAGE_URL + details['Poster']

        streaming_data = get_streaming_providers(details.get('Title', ''), imdb_id=imdb_id)
        return render_template('movie_details.html',
                               movie=details,
                               imdb_id=imdb_id,
                               my_rating=get_user_rating(session['user_id'], imdb_id),
                               reason=match_reason(details.get('Genre', '').split(', '), get_taste()),
                               streaming=streaming_data)
    except Exception as e:
        logger.error(f"Error in movie_details route: {e}")
        return render_template('error.html', title="We couldn't load that movie", message="Try again in a few minutes."), 500

CAST_LIMIT = 500  # a series that ran for twenty years has thousands

@app.route('/movie/<imdb_id>/cast')
@login_required
def movie_cast(imdb_id):
    movie = get_movie_details(imdb_id) if MOVIE_ID.fullmatch(imdb_id) else None
    # A series' plain credits hold only the newest season, its aggregate ones everybody, with a list of roles
    cast = movie and (tmdb_get(tmdb_path(imdb_id) + ('/aggregate_credits' if is_series(imdb_id) else '/credits')) or {}).get('cast')
    if not cast:
        return render_template('error.html', title="We can't show that cast",
                               message="The link may be wrong, or our movie source may be busy. Try again in a few minutes."), 404
    return render_template('cast.html', movie=movie, imdb_id=imdb_id, cast=cast[:CAST_LIMIT], total=len(cast))

# TMDB's ids of the streaming services in India that people can tick
# shortcut: a fixed list, and a service that merges gets a new id (JioHotstar did); then change it here, from TMDB's /watch/providers/movie
SERVICES = {8: 'Netflix', 119: 'Prime Video', 2336: 'JioHotstar', 232: 'Zee5', 237: 'Sony Liv', 561: 'Lionsgate Play', 11: 'MUBI', 350: 'Apple TV'}
STREAMING = ('flatrate', 'free', 'ads')  # not films to rent or buy
ROOM_FILMS = 10
ROOM_CHOICE = 40    # unseen films to pick those from
ROOM_SECONDS = 5    # for the lists of films, and as long again to look up who can stream them: the free web host answers one visitor at a time
ROOM_PEOPLE = 10
ROOMS_PER_HOST = 5
ROOM_LIFE = 7 * 86400

def listed(names):
    """'Ana', 'Ana and Ben' or 'Ana, Ben and Cy'."""
    return ' and '.join(filter(None, [', '.join(names[:-1]), names[-1]]))

def get_services(user_ids):
    """The streaming services each of these users ticked, as {user_id: {8, 119}}."""
    with sqlite3.connect(DB_PATH) as conn:
        saved = dict(conn.execute(f"SELECT user_id, ids FROM services WHERE user_id IN ({','.join('?' * len(user_ids))})", user_ids))
    return {user_id: SERVICES.keys() & json.loads(saved.get(user_id, '[]')) for user_id in user_ids}

def save_services(user_id):
    ticked = [i for i in SERVICES if str(i) in request.form.getlist('service')]
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("INSERT OR REPLACE INTO services (user_id, ids) VALUES (?, ?)", (user_id, json.dumps(ticked)))

def shared_services(groups, missing=0):
    """Every smallest set of services that serves all these people, or all but `missing` of them. A film on every service of one
    such set is a film they can all stream: with {Netflix, Prime} and {Prime, Zee5} that is Prime, or Netflix and Zee5."""
    found = []
    ticked = sorted(set().union(*groups))
    for size in range(len(ticked) + 1):
        for some in map(set, combinations(ticked, size)):
            if sum(not group & some for group in groups) <= missing and not any(smaller <= some for smaller in found):
                found.append(some)
    return [tuple(sorted(some)) for some in found]

def rank_for_group(films, tastes, seen):
    """Best first for everybody: the average of their scores plus the lowest one, so a film one person would hate drops.
    Films somebody has seen come last."""
    scores = {}
    for taste in tastes or [np.zeros(VECTOR_LEN)]:
        for score, film in _score_candidates(films, taste):
            scores.setdefault(film['imdb_id'], []).append(score)
    return sorted((f for f in films if f['imdb_id'] in scores),
                  key=lambda f: (f['imdb_id'] in seen, -np.mean(scores[f['imdb_id']]) - min(scores[f['imdb_id']])))

def streamed_on(imdb_id):
    """Those of SERVICES that have this film in India."""
    region = ((tmdb_cached(tmdb_path(imdb_id) + '/watch/providers') or {}).get('results') or {}).get('IN', {})
    return SERVICES.keys() & {p['provider_id'] for kind in STREAMING for p in region.get(kind, [])}

def find_room_films(user_ids, past):
    """Films for these people to vote on, best first, as [{'id', 'on': {user_id: which of their services have it}}]. First those everyone
    can stream. Only when these run out come films that all but one can stream, then all but two. Who ticked no service limits nothing."""
    ticked = {user_id: services for user_id, services in get_services(user_ids).items() if services}
    groups = list(ticked.values())
    tastes = [np.sum(q, axis=0) for q in map(load_user_q_values, user_ids) if q]
    together = sum((t[:len(GENRES)] / max(1, np.abs(t[:len(GENRES)]).max()) for t in tastes), np.zeros(len(GENRES)))
    top_genres = '|'.join(str(GENRE_IDS[GENRES[i]]) for i in np.argsort(-together)[:3] if together[i] > 0)
    seen = set().union(*map(get_seen_ids, user_ids))
    with sqlite3.connect(DB_PATH) as conn:
        passed = {row[0] for row in conn.execute(f"SELECT imdb_id FROM preferences WHERE action = 'dislike' AND user_id IN ({','.join('?' * len(user_ids))})", user_ids)}
    exclude = passed | set(past)

    films, on, started = [], {}, time.time()
    for missing in range(max(1, len(groups))):
        pool, ended = {}, set()
        for genres, page, some in product(dict.fromkeys((top_genres, '')), range(1, 6), shared_services(groups, missing)):
            if len(pool.keys() - seen) >= ROOM_CHOICE or time.time() - started > ROOM_SECONDS:
                break
            if (genres, some) in ended:
                continue
            params = {'sort_by': 'popularity.desc', 'vote_count.gte': 100, 'vote_average.gte': MIN_RATING, 'page': page}
            if genres:
                params['with_genres'] = genres
            if some:  # a comma means on all of them
                params.update(watch_region='IN', with_watch_providers=','.join(map(str, some)), with_watch_monetization_types='|'.join(STREAMING))
            found = (tmdb_cached('/discover/movie', **params) or {}).get('results', [])
            if len(found) < 20:
                ended.add((genres, some))
            for m in _stories(found):
                if adopt(m) not in exclude:
                    pool[m['imdb_id']] = m
                    on.setdefault(m['imdb_id'], set()).update(some)
        for card in _take_movies(rank_for_group(list(pool.values()), tastes, seen), ROOM_CHOICE, exclude):
            if len(films) >= ROOM_FILMS:
                break
            services = on[card['imdb_id']]
            if missing:  # found by the services of some people: ask who else has it, as the card names those who don't
                asked = time.time() - started < 2 * ROOM_SECONDS and streamed_on(card['imdb_id'])
                if not asked:
                    continue  # no answer: a film less beats a card that may be wrong
                services |= asked
            films.append({'id': card['imdb_id'], 'on': {user_id: sorted(theirs & services) for user_id, theirs in ticked.items()}})
        if len(films) >= ROOM_FILMS:
            break
    return sorted(films, key=lambda f: list(f['on'].values()).count([]))

def streaming_note(film, people):
    """Who can stream this film of a room, for its card: ("Ben can't stream this", 'Ana: Netflix'). Empty when nobody ticked a service."""
    on = [(p['name'], film['on'][str(p['id'])]) for p in people if str(p['id']) in film['on']]  # as it was when the films were found
    have, lack = [name for name, theirs in on if theirs], [name for name, theirs in on if not theirs]
    if not on:
        return '', ''
    can = f"{listed(lack)} can't stream this" if lack else f"{'Everyone' if len(on) == len(people) else listed(have)} can stream this"
    return can, ', '.join(f"{name}: {service_names(theirs)}" for name, theirs in on if theirs)

def service_names(ids):
    return ' or '.join(name for i, name in SERVICES.items() if i in ids)

def shown_name(username):
    """What others see. Some older accounts have an email address as username: of that only the first letters."""
    return (re.match(r'[^\W\d_]+', username) or ['A friend'])[0] if '@' in username else username

def get_room(code):
    """The room with this code and the people in it, or None. Its phase is 'lobby', then 'vote', then 'winner'."""
    with sqlite3.connect(DB_PATH) as conn:
        found = conn.execute("SELECT host, films, past, winner FROM rooms WHERE code = ? AND created > ?", (code, int(time.time()) - ROOM_LIFE)).fetchone()
        people = conn.execute("""SELECT user_id, username, (SELECT COUNT(*) FROM room_votes v WHERE v.code = m.code AND v.user_id = m.user_id)
                                 FROM room_members m JOIN users ON users.id = m.user_id WHERE m.code = ? ORDER BY m.rowid""", (code,)).fetchall()
    if not found or not people:
        return None
    host, films, past, winner = found
    services = get_services([p[0] for p in people])
    people = [{'id': user_id, 'name': shown_name(name), 'votes': votes, 'services': services[user_id]} for user_id, name, votes in people]
    room = {'code': code, 'host': host, 'films': json.loads(films or '[]'), 'past': json.loads(past), 'winner': winner, 'people': people,
            'phase': 'lobby' if films is None else 'vote' if winner is None else 'winner',
            'host_name': next((p['name'] for p in people if p['id'] == host), '')}
    room['me'] = next((p for p in people if p['id'] == session.get('user_id')), None)
    room['key'] = f"{room['phase']}-{len(room['past'])}"  # changes when everyone's page has to
    done = sum(p['votes'] >= len(room['films']) for p in people)
    room['status'] = (f"{done} of {len(people)} {'person is' if len(people) == 1 else 'people are'} done" if room['phase'] == 'vote' else
                      f"{len(people)} people are here" if len(people) > 1 else "Only you so far. Share the link.")
    return room

def delete_room(conn, code):
    for table in ('rooms', 'room_members', 'room_votes'):
        conn.execute(f"DELETE FROM {table} WHERE code = ?", (code,))

def count_votes(conn, code, early=False):
    """Once everyone judged every film, or right now for `early`, name the winner: most likes, and on a tie the film higher in the list. '' when nobody liked any."""
    films = [f['id'] for f in json.loads(conn.execute("SELECT films FROM rooms WHERE code = ?", (code,)).fetchone()[0])]
    people = conn.execute("SELECT COUNT(*) FROM room_members WHERE code = ?", (code,)).fetchone()[0]
    votes = conn.execute("SELECT imdb_id, liked FROM room_votes WHERE code = ?", (code,)).fetchall()
    if early or len(votes) >= people * len(films):
        likes = [imdb_id for imdb_id, liked in votes if liked]
        conn.execute("UPDATE rooms SET winner = ? WHERE code = ? AND winner IS NULL", (max(films, key=likes.count) if likes else '', code))

def room_closed():
    return render_template('error.html', title="This room is closed",
                           message="The host closed it, it is older than a week, or the link is wrong."), 404

@app.route('/movie-night', methods=['GET', 'POST'])
@login_required
def movie_night():
    """Start a room, or go back to one."""
    user_id = session['user_id']
    if request.method == 'POST':
        save_services(user_id)
        code, now = secrets.token_hex(6), int(time.time())
        with sqlite3.connect(DB_PATH) as conn:
            for (old,) in conn.execute("SELECT code FROM rooms WHERE created <= ?", (now - ROOM_LIFE,)).fetchall():
                delete_room(conn, old)
            opened = conn.execute("INSERT INTO rooms (code, host, created) SELECT ?, ?, ? WHERE (SELECT COUNT(*) FROM rooms WHERE host = ?) < ?",
                                  (code, user_id, now, user_id, ROOMS_PER_HOST)).rowcount
            if opened:
                conn.execute("INSERT INTO room_members (code, user_id) VALUES (?, ?)", (code, user_id))
        if opened:
            return redirect(url_for('room', code=code))
        flash(f"You already have {ROOMS_PER_HOST} rooms open. Close one first.", 'error')
    with sqlite3.connect(DB_PATH) as conn:
        codes = [row[0] for row in conn.execute("SELECT code FROM room_members WHERE user_id = ? ORDER BY rowid DESC", (user_id,))]
    return render_template('movie_night.html', services=SERVICES, mine=get_services([user_id])[user_id], rooms=list(filter(None, map(get_room, codes))),
                           listed=listed, film=next((m for m in get_landing_movies() if m['backdrop']), None))

@app.route('/room/<code>')
def room(code):
    """One page for joining, waiting, voting and the winner. Opening it never joins: chat apps open links too, to preview them."""
    room = get_room(code)
    if not room:
        return room_closed()
    if 'user_id' not in session:
        session['invited'] = code
        flash(f"{room['host_name']} invited you to a movie night. Create an account or sign in to join.", 'success')
        return redirect(url_for('register'))
    me, cards, winner = room['me'], [], None
    if me and room['phase'] == 'vote':
        with sqlite3.connect(DB_PATH) as conn:
            judged = {row[0] for row in conn.execute("SELECT imdb_id FROM room_votes WHERE code = ? AND user_id = ?", (code, me['id']))}
        films = {f['id']: f for f in room['films'] if f['id'] not in judged}
        cards = [{**card, 'streams': streaming_note(films[card['imdb_id']], room['people'])} for card in (get_cards(list(films)) if films else [])]
    elif me and room['winner']:
        with sqlite3.connect(DB_PATH) as conn:
            likes = conn.execute("SELECT COUNT(*) FROM room_votes WHERE code = ? AND imdb_id = ? AND liked", (code, room['winner'])).fetchone()[0]
        on = next(f['on'] for f in room['films'] if f['id'] == room['winner'])
        winner = {**(get_cards([room['winner']]) or [{'title': "We can't load the film right now"}])[0], 'imdb_id': room['winner'], 'likes': likes,
                  'where': on and [(p['name'], service_names(on.get(str(p['id']), [])) or ('not on their services' if str(p['id']) in on else "didn't pick any services"))
                                   for p in room['people']]}
    response = make_response(render_template('room.html', room=room, cards=cards, winner=winner, services=SERVICES, service_names=service_names,
        mine=get_services([session['user_id']])[session['user_id']], full=len(room['people']) >= ROOM_PEOPLE, listed=listed,
        nothing_shared=all([] in f['on'].values() for f in room['films']),
        film=next((m for m in get_landing_movies() if m['backdrop']), None) if not winner else None))
    response.headers['Cache-Control'] = 'no-store'  # Back must not deal cards that were judged already
    return response

@app.route('/room/<code>/state')
@login_required
def room_state(code):
    """What every open room page asks for, again and again: has something changed?"""
    room = get_room(code)
    if not room or not room['me']:
        return jsonify({'error': 'Not in this room'}), 404
    return jsonify({'key': room['key'], 'status': room['status'], 'people': render_template('room_people.html', room=room, service_names=service_names)})

@app.route('/room/<code>/<action>', methods=['POST'])
@login_required
def room_action(code, action):
    """Everything people do in a room. What someone may not do, or not any more, changes nothing and shows them the room as it is now."""
    room = get_room(code)
    if not room:
        return room_closed()
    me, phase = room['me'], room['phase']
    host = me and me['id'] == room['host']
    here = redirect(url_for('room', code=code))

    if action == 'vote':
        imdb_id, vote = request.form.get('imdb_id'), request.form.get('action')
        if not me or phase != 'vote' or vote not in ('like', 'dislike', 'undo') or imdb_id not in [f['id'] for f in room['films']]:
            return jsonify({'success': False, 'error': "That vote doesn't count"}), 409
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("DELETE FROM room_votes WHERE code = ? AND user_id = ? AND imdb_id = ?", (code, me['id'], imdb_id))
            if vote != 'undo':
                conn.execute("INSERT INTO room_votes (code, user_id, imdb_id, liked) VALUES (?, ?, ?, ?)", (code, me['id'], imdb_id, vote == 'like'))
            count_votes(conn, code)
        return jsonify({'success': True, 'movies': []})

    if action == 'join' and not me:
        if phase != 'lobby':
            return here
        save_services(session['user_id'])
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("INSERT INTO room_members (code, user_id) SELECT ?, ? WHERE (SELECT COUNT(*) FROM room_members WHERE code = ?) < ?",
                         (code, session['user_id'], code, ROOM_PEOPLE))
    elif action == 'services' and me and phase == 'lobby':
        save_services(me['id'])
        flash("Your services are saved.", 'success')
    elif action == 'find' and host and phase == 'lobby':
        if len(room['people']) < 2:
            flash("Share the link first. A movie night needs at least two people.", 'error')
            return here
        films = find_room_films([p['id'] for p in room['people']], room['past'])
        if not films:
            flash("We couldn't find films right now. Try again in a few minutes.", 'error')
            return here
        with sqlite3.connect(DB_PATH) as conn:
            for film in films:
                keep_card(conn, film['id'])
            conn.execute("UPDATE rooms SET films = ? WHERE code = ? AND films IS NULL", (json.dumps(films), code))
    elif action == 'finish' and host and phase == 'vote':
        with sqlite3.connect(DB_PATH) as conn:
            count_votes(conn, code, early=True)
    elif action == 'reset' and host and phase != 'lobby':
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("UPDATE rooms SET films = NULL, winner = NULL, past = ? WHERE code = ?", (json.dumps(room['past'] + [f['id'] for f in room['films']]), code))
            conn.execute("DELETE FROM room_votes WHERE code = ?", (code,))
    elif action == 'leave' and me:
        who = request.form.get('who', me['id'], type=int)
        if who != me['id'] and not host:
            return here
        with sqlite3.connect(DB_PATH) as conn:
            if who == room['host']:
                delete_room(conn, code)
            else:
                conn.execute("DELETE FROM room_members WHERE code = ? AND user_id = ?", (code, who))
                conn.execute("DELETE FROM room_votes WHERE code = ? AND user_id = ?", (code, who))
                if phase == 'vote':
                    count_votes(conn, code)  # they may have been the last one everybody waited for
        return redirect(url_for('movie_night')) if who == me['id'] else here
    return here

init_db()

if __name__ == '__main__':
    # The debugger can run any code, so it is off unless asked for, and only this computer can connect
    app.run(debug=os.environ.get('FLASK_DEBUG', '').lower() in ('1', 'true'), host='127.0.0.1', port=5000)