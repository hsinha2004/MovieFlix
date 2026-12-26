# MovieFlix

Like or pass on a few movies, and MovieFlix works out which genres you enjoy and suggests movies and series to watch next.

**Try it:** [hsinha2004.pythonanywhere.com](https://hsinha2004.pythonanywhere.com). The front page lets you judge this week's trending movies without an account.

![The MovieFlix home page: a top pick with its film still, and "Your taste" bars for five genres](./images/movieflix.png)

By Harsh Sinha and Ankit Kumar.

## What it does

- **Discover:** judge one title at a time: movies, series or a mix of both. Do it by swiping, clicking or pressing the arrow keys. Skip one you haven't seen: it changes nothing about your taste. Undo takes back the last one.
- **Your taste:** a bar for each of your top genres. The bars move with every like, pass and undo, so you can see what the app has learned.
- **Home:** a slideshow of five top picks, movies and series in turn, each with the reason it was picked, then rows: more top picks, series for you, movies like the ones you enjoyed ("Because you liked ..."), trending movies, eight genres with your favourites first, and the highest rated.
- **Movies** and **Series:** the same kind of page as Home, for one kind only. Both follow the same taste, so a movie you like also shapes your series. Movies also has a row of what is new in Indian cinemas. News, talk shows, soaps and reality shows are left out.
- **Movie night:** pick a film together. Send friends a link, everyone swipes the same ten films, and the one with the most likes wins. Say which streaming services you have, if you like, and films you can all stream come first.
- **My list:** every movie and series you liked, passed on or rated, newest first. Press a lit heart or cross again to take it back.
- **Movie and series pages:** plot, rating, length or number of seasons, director or creator, full cast, where to stream it, and your own star rating.
- **Search:** any movie or series in the TMDB catalogue, in two groups.
- Works on phones and computers, in light and dark mode, and with a keyboard.
- **Install it as an app:** on Android, open the site in Chrome, tap the three-dot menu, then "Install app" or "Add to Home screen". On an iPhone, use Share, then "Add to Home Screen". It needs the internet.

## How recommendations work

MovieFlix learns preferences from rewards. It is a simple, explainable method, not a neural network.

1. Every movie becomes a list of numbers. Eighteen of them say which genres it has.
2. Each reaction is a reward: like is +1, pass is -1, and star ratings run from -1 (one star) to +1 (five stars). The reward times the movie's numbers is saved for that user.
3. The sum of a user's rewards is their taste: one score per genre.
4. Your two newest favourites (a like, or 4 or 5 stars) bring in the movies TMDB recommends next to them. Those and this week's popular movies are ranked by how well their genres match your taste, with a small boost for recent and well-rated ones.
5. A movie you liked, passed on or rated is never suggested again. A skipped one only stays out of Discover.
6. In Discover, about one batch in four ignores your taste and shows popular titles instead, so new genres still turn up.

Each user's likes affect only their own suggestions. The table that stores the rewards is named `q_table_users`, but the method has no states or future rewards, so it is not Q-learning in the strict sense.

## How movie night picks ten films

1. Each person's taste gives a film a score. The group's score is the average plus the lowest one, so a film that one person would dislike drops down the list.
2. Films on everyone's streaming services in India come first. If there are fewer than ten, films that some people can't stream fill the list, and the card names them. People who ticked no service don't limit anything.
3. Films that anyone passed on stay out, and films that anyone liked or rated before come last.
4. Voting ends when everyone has judged every film, or when the host ends it. In a tie, the film higher in the list wins.

A room holds two to ten people with an account, and closes after a week. Opening the link doesn't join you, and votes don't change your taste. The free web host has no WebSockets, so each open room page asks the server every two seconds whether something changed.

## Run it on your computer

You need Python 3.9 or newer and a free [TMDB API key](https://www.themoviedb.org/settings/api).

```bash
git clone https://github.com/hsinha2004/MovieFlix.git
cd MovieFlix
python -m venv .venv
.venv\Scripts\activate          # Mac or Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env`:

| Setting | What it is |
|---|---|
| `FLASK_SECRET_KEY` | A long random text that signs login cookies. The app will not start without it. |
| `TMDB_API_KEY` | Your TMDB key. |
| `FLASK_DEBUG` | `True` turns on Flask's debugger while you work on the code. Leave it `False` otherwise. |

Then:

```bash
python app.py        # http://127.0.0.1:5000
python test_app.py   # the tests; prints "ok" and needs no internet
```

## Files

```
app.py               Routes, recommendations, TMDB calls and the database
wsgi.py              Entry point for a web host
test_app.py          Tests
static/app.css       All shared styles, light and dark
static/app.js        Likes, taste bars, poster rows and the deck of cards
static/room.js       Movie night: keeps an open room up to date, and shares its link
static/manifest.json Name, icon and colours of the installed phone app
templates/base.html  Page frame: header, phone tab bar, credits
templates/_ui.html   Shared pieces: icons, posters, taste bars, deck
templates/           One file per page
```

![Diagram: pages talk to the Flask app, which uses SQLite and the TMDB API](./images/system-architecture.svg)

## Safety and reliability

- Passwords are stored hashed. Five wrong passwords for a username lock it for 15 minutes, but only for the internet address they came from, so a stranger can't lock you out. One address gets 50 tries in that time, new accounts included.
- Forms sent from other websites are refused, and other sites cannot show MovieFlix in a frame.
- You stay signed in for 30 days, or until you sign out. That ends the login on the server too, so a stolen copy of the cookie stops working. Changing your password, at the bottom of every page, signs out all your other devices.
- Login cookies are sent over HTTPS only. Requests larger than any form here are refused. The TMDB key is removed from the logs.
- If TMDB stops answering, pages say so quickly instead of hanging, and recover by themselves.

## Credits

Movie data and images come from [TMDB](https://www.themoviedb.org). This product uses the TMDB API but is not endorsed or certified by TMDB. Streaming information comes from [JustWatch](https://www.justwatch.com).

## License

[MIT](LICENSE)
