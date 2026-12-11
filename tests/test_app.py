import app as app_module


def create_link(client, url="https://example.com", **extra):
    """Helper: submit the form like a browser would."""
    return client.post("/", data={"url": url, **extra})


def first_code(redis_db):
    """Helper: return the code of the first stored link."""
    return redis_db.zrange("links", 0, -1)[0]


# ---------- creating links ----------
def test_home_page_loads(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Your links" in response.data


def test_create_link_with_random_code(client, redis_db):
    response = create_link(client)
    assert response.status_code == 302  # redirected back to the home page

    code = first_code(redis_db)
    assert len(code) == 6
    assert redis_db.hget(f"link:{code}", "url") == "https://example.com"
    assert redis_db.hget(f"link:{code}", "clicks") == "0"


def test_url_without_scheme_gets_https(client, redis_db):
    create_link(client, url="example.com")
    code = first_code(redis_db)
    assert redis_db.hget(f"link:{code}", "url") == "https://example.com"


def test_invalid_url_is_rejected(client, redis_db):
    create_link(client, url="not a url")
    assert redis_db.zcard("links") == 0


def test_custom_alias(client, redis_db):
    create_link(client, alias="my-cv")
    assert redis_db.hget("link:my-cv", "url") == "https://example.com"


def test_duplicate_alias_is_rejected(client, redis_db):
    create_link(client, url="https://first.com", alias="taken")
    create_link(client, url="https://second.com", alias="taken")
    # The first link must not be overwritten
    assert redis_db.hget("link:taken", "url") == "https://first.com"
    assert redis_db.zcard("links") == 1


def test_invalid_alias_is_rejected(client, redis_db):
    create_link(client, alias="a!")  # too short and has a bad character
    assert redis_db.zcard("links") == 0


# ---------- redirect and click counting ----------
def test_redirect_goes_to_original_url(client):
    create_link(client, alias="go-test", url="https://example.com/page")
    response = client.get("/go-test")
    assert response.status_code == 302
    assert response.headers["Location"] == "https://example.com/page"


def test_clicks_are_counted(client, redis_db):
    create_link(client, alias="count-me")
    for _ in range(3):
        client.get("/count-me")
    assert redis_db.hget("link:count-me", "clicks") == "3"
    # The per-day counter for the chart is updated too
    assert sum(int(v) for v in redis_db.hgetall("daily:count-me").values()) == 3


def test_unknown_code_returns_404(client):
    assert client.get("/doesnotexist").status_code == 404


# ---------- expiry ----------
def test_expiry_sets_a_ttl(client, redis_db):
    create_link(client, alias="temp-link", expiry="1h")
    ttl = redis_db.ttl("link:temp-link")
    assert 0 < ttl <= 3600


def test_no_expiry_means_no_ttl(client, redis_db):
    create_link(client, alias="forever", expiry="never")
    assert redis_db.ttl("link:forever") == -1  # -1 = no expiry


# ---------- delete, stats, QR ----------
def test_delete_removes_the_link(client, redis_db):
    create_link(client, alias="bye-bye")
    client.post("/delete/bye-bye")
    assert not redis_db.exists("link:bye-bye")
    assert redis_db.zcard("links") == 0
    assert client.get("/bye-bye").status_code == 404


def test_stats_page(client):
    create_link(client, alias="stats-me")
    response = client.get("/stats/stats-me")
    assert response.status_code == 200
    assert b"Total clicks" in response.data


def test_stats_for_unknown_link_is_404(client):
    assert client.get("/stats/nope").status_code == 404


def test_qr_code_is_an_svg(client):
    create_link(client, alias="qr-me")
    response = client.get("/qr/qr-me")
    assert response.status_code == 200
    assert response.mimetype == "image/svg+xml"
    assert b"<svg" in response.data


# ---------- rate limiting ----------
def test_rate_limit_blocks_after_the_limit(client):
    statuses = [create_link(client).status_code for _ in range(app_module.RATE_LIMIT + 2)]
    assert statuses[: app_module.RATE_LIMIT] == [302] * app_module.RATE_LIMIT
    assert statuses[app_module.RATE_LIMIT :] == [429, 429]