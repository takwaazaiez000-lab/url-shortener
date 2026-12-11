import io
import os
import random
import re
import string
import time
from datetime import date, datetime, timedelta
from urllib.parse import urlparse

import redis
import segno
from flask import Flask, Response, abort, flash, redirect, render_template, request, url_for

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-me")

r = redis.Redis(
    host=os.environ.get("REDIS_HOST", "localhost"),
    port=int(os.environ.get("REDIS_PORT", 6379)),
    decode_responses=True,
)

ALPHABET = string.ascii_letters + string.digits
ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]{3,30}$")

# Expiry choices shown in the form -> lifetime in seconds (None = never)
EXPIRY_CHOICES = {
    "never": None,
    "1h": 3600,
    "1d": 86400,
    "7d": 7 * 86400,
    "30d": 30 * 86400,
}

# Rate limit: max links one IP address can create per time window
RATE_LIMIT = 10
RATE_WINDOW = 60  # seconds


# ---------- helpers ----------
def is_rate_limited():
    """Count this request for the visitor's IP; True if over the limit."""
    key = f"rate:create:{request.remote_addr}"
    pipe = r.pipeline()
    pipe.incr(key)
    pipe.expire(key, RATE_WINDOW, nx=True)  # start the timer only on the first request
    count, _ = pipe.execute()
    return count > RATE_LIMIT


def is_valid_url(url):
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return False
    host = parts.hostname or ""
    # no spaces, and the host must look like a domain (or be localhost)
    return " " not in url and ("." in host or host == "localhost")

def human_ttl(seconds):
    """Turn Redis TTL (seconds) into a short readable text."""
    if seconds < 0:  # -1 = no expiry
        return "Never"
    if seconds < 3600:
        return f"{max(seconds // 60, 1)} min"
    if seconds < 86400:
        return f"{seconds // 3600} h"
    return f"{seconds // 86400} d"


# ---------- pages ----------
@app.route("/", methods=["GET", "POST"])
def index():
    if request.method == "POST":
        if is_rate_limited():
            abort(429)

        url = request.form.get("url", "").strip()
        alias = request.form.get("alias", "").strip()
        ttl = EXPIRY_CHOICES.get(request.form.get("expiry", "never"))

        if url and "://" not in url:
            url = "https://" + url
        if not is_valid_url(url):
            flash("Please enter a valid URL.")
            return redirect(url_for("index"))

        # HSETNX only sets the field if it does not exist yet, so it
        # "claims" the code atomically (no two links can get the same code).
        if alias:
            if not ALIAS_RE.match(alias):
                flash("Alias: 3-30 characters, letters, numbers, - or _ only.")
                return redirect(url_for("index"))
            code = alias
            if not r.hsetnx(f"link:{code}", "url", url):
                flash("That alias is already taken.")
                return redirect(url_for("index"))
        else:
            while True:
                code = "".join(random.choices(ALPHABET, k=6))
                if r.hsetnx(f"link:{code}", "url", url):
                    break

        now = time.time()
        pipe = r.pipeline()
        pipe.hset(f"link:{code}", mapping={"clicks": 0, "created": now})
        if ttl:
            pipe.expire(f"link:{code}", ttl)  # Redis deletes it automatically
        pipe.zadd("links", {code: now})
        pipe.execute()

        flash(f"Short link created: {request.host_url}{code}")
        return redirect(url_for("index"))

    links = []
    for code in r.zrevrange("links", 0, 49):
        key = f"link:{code}"
        data = r.hgetall(key)
        if not data:  # expired or deleted -> clean the index
            r.zrem("links", code)
            continue
        links.append(
            {
                "code": code,
                "url": data["url"],
                "clicks": int(data["clicks"]),
                "short": request.host_url + code,
                "expires": human_ttl(r.ttl(key)),
            }
        )
    return render_template("index.html", links=links)


@app.route("/stats/<code>")
def stats(code):
    key = f"link:{code}"
    data = r.hgetall(key)
    if not data:
        abort(404)

    daily = r.hgetall(f"daily:{code}")  # {"2026-12-11": "5", ...}
    labels, values = [], []
    for i in range(13, -1, -1):  # last 14 days, oldest first
        d = (date.today() - timedelta(days=i)).isoformat()
        labels.append(d[5:])  # MM-DD
        values.append(int(daily.get(d, 0)))

    return render_template(
        "stats.html",
        code=code,
        short=request.host_url + code,
        url=data["url"],
        clicks=int(data["clicks"]),
        created=datetime.fromtimestamp(float(data["created"])).strftime("%Y-%m-%d %H:%M"),
        expires=human_ttl(r.ttl(key)),
        labels=labels,
        values=values,
    )


@app.route("/qr/<code>")
def qr(code):
    if not r.exists(f"link:{code}"):
        abort(404)
    short = request.host_url + code
    buf = io.BytesIO()
    segno.make(short, error="m").save(buf, kind="svg", scale=8, border=2)
    return Response(buf.getvalue(), mimetype="image/svg+xml")


@app.post("/delete/<code>")
def delete(code):
    r.delete(f"link:{code}", f"daily:{code}")
    r.zrem("links", code)
    flash("Link deleted.")
    return redirect(url_for("index"))


@app.route("/<code>")
def go(code):
    key = f"link:{code}"
    url = r.hget(key, "url")
    if not url:
        abort(404)

    pipe = r.pipeline()
    pipe.hincrby(key, "clicks", 1)
    pipe.hincrby(f"daily:{code}", date.today().isoformat(), 1)
    pipe.execute()

    # Make the daily stats expire together with the link
    ttl = r.ttl(key)
    if ttl > 0:
        r.expire(f"daily:{code}", ttl)

    # 302 = temporary redirect, so every click reaches the server and is counted
    return redirect(url, code=302)


@app.errorhandler(429)
def too_many_requests(_):
    return "Too many requests. Please wait a minute and try again.", 429


@app.errorhandler(404)
def not_found(_):
    return "Link not found (it may have expired or been deleted).", 404


if __name__ == "__main__":
    app.run(debug=True, port=5001)