"""Simulatore della Instagram Graph API (solo per test automatici e modalità DEMO).

Riproduce i FORMATI di risposta documentati da Meta (total_value, time_series, paging, errori #100/#190)
così da poter verificare l'intera pipeline senza accesso alla rete. I numeri generati sono sintetici:
gli account demo sono marcati `is_demo=True` e la UI mostra un'etichetta "DATI DIMOSTRATIVI".
"""
from __future__ import annotations

import io
import json
import math
import random
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import httpx

TOPICS = [
    ("skincare routine", "educativo", "#skincareroutine", "Come costruire una routine skincare in 3 passaggi"),
    ("errori comuni", "educativo", "#erroriskincare", "3 errori che rovinano la tua pelle (il secondo lo fanno tutti)"),
    ("ingredienti", "informativo", "#ingredienti", "Niacinamide: cosa fa davvero?"),
    ("dietro le quinte", "emozionale", "#behindthescenes", "Una giornata nel nostro laboratorio"),
    ("offerte", "promozionale", "#promo", "Solo questa settimana: -20% sul siero viso"),
    ("testimonianze", "emozionale", "#recensioni", "La storia di Giulia: 3 mesi dopo"),
]
CTAS = ["Salva questo post per non dimenticarlo!", "Scrivici nei commenti la tua domanda 👇", "Prenota la tua consulenza dal link in bio",
        "Condividilo con un'amica che ne ha bisogno", ""]


def _rng(*keys) -> random.Random:
    import hashlib
    seed = hashlib.sha256("|".join(("alchimia-sim",) + tuple(str(k) for k in keys)).encode()).hexdigest()
    return random.Random(int(seed[:12], 16))


def _jpeg(color: tuple[int, int, int]) -> bytes:
    try:
        from PIL import Image
        img = Image.new("RGB", (320, 400), color)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=70)
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return b""


class GraphSimulator:
    _shared: "GraphSimulator | None" = None

    def __init__(self, ig_user_id: str = "17841400000000001", username: str = "demo_skin_lab", followers: int = 8400,
                 days: int = 150, posts_per_week: float = 4.0, unsupported_account: tuple[str, ...] = ("profile_views",),
                 now: datetime | None = None):
        self.ig_user_id = ig_user_id
        self.username = username
        self.followers0 = followers
        self.now = now or datetime.now(timezone.utc)
        self.unsupported_account = set(unsupported_account)
        self.revoked_tokens: set[str] = set()
        self.calls: list[str] = []
        self.media = self._gen_media(days, posts_per_week)

    @classmethod
    def shared(cls) -> "GraphSimulator":
        if cls._shared is None:
            cls._shared = cls()
        return cls._shared

    # ------------------------------------------------------------ dati sintetici
    def _gen_media(self, days: int, ppw: float) -> list[dict]:
        r = _rng(self.ig_user_id, "media")
        out = []
        t = self.now - timedelta(days=days)
        i = 0
        while t < self.now - timedelta(hours=6):
            t += timedelta(hours=r.uniform(24, 24 * 7 / ppw * 1.6))
            if t >= self.now - timedelta(hours=3):
                break
            i += 1
            fmt = r.choices(["REELS", "CAROUSEL_ALBUM", "IMAGE"], [0.5, 0.3, 0.2])[0]
            topic, intent, tag, hook = TOPICS[r.randrange(len(TOPICS))]
            talking = fmt == "REELS" and r.random() < 0.5
            cta = r.choice(CTAS)
            # "qualità" nascosta: i pattern che il motore deve riuscire a scoprire
            q = 1.0
            if fmt == "REELS" and intent == "educativo" and talking:
                q *= 1.45
            if intent == "promozionale":
                q *= 0.7
            q *= r.lognormvariate(0, 0.25)
            hour = r.choice([8, 12, 13, 18, 19, 21])
            ts = t.replace(hour=hour, minute=r.randrange(60), second=0, microsecond=0)
            base_reach = {"REELS": 3200, "CAROUSEL_ALBUM": 1700, "IMAGE": 1100}[fmt]
            reach = int(base_reach * q)
            views = int(reach * {"REELS": 1.9, "CAROUSEL_ALBUM": 2.6, "IMAGE": 1.3}[fmt])
            likes = int(reach * r.uniform(0.035, 0.06) * (1.1 if intent == "emozionale" else 1))
            comments = int(reach * r.uniform(0.002, 0.006) * (2 if "commenti" in cta else 1))
            saved = int(reach * (0.045 if fmt == "CAROUSEL_ALBUM" else 0.012) * r.uniform(0.7, 1.3) * (1.6 if "Salva" in cta else 1))
            shares = int(reach * r.uniform(0.004, 0.012) * (1.8 if "Condividi" in cta else 1))
            caption = f"{hook}\n\nSpiegazione e consigli pratici sul tema {topic}.\n\n{cta}\n\n{tag} #skincare #beauty"
            out.append({
                "id": f"1790{i:011d}", "media_type": "VIDEO" if fmt == "REELS" else fmt,
                "media_product_type": "REELS" if fmt == "REELS" else "FEED",
                "timestamp": ts.strftime("%Y-%m-%dT%H:%M:%S+0000"), "caption": caption,
                "permalink": f"https://www.instagram.com/p/SIM{i:05d}/",
                "_final": {"reach": reach, "views": views, "likes": likes, "comments": comments, "saved": saved, "shares": shares,
                           "profile_visits": int(reach * r.uniform(0.008, 0.02)), "follows": int(reach * r.uniform(0.001, 0.004)),
                           "bio": int(reach * r.uniform(0.0, 0.003) * (3 if "link in bio" in cta else 1)),
                           "avg_watch": int(r.uniform(4000, 11000) * (1.3 if talking else 1))},
                "_children": 6 if fmt == "CAROUSEL_ALBUM" else 0,
                "_color": (r.randrange(120, 230), r.randrange(100, 200), r.randrange(120, 230)),
            })
        return out

    def _maturity(self, m: dict, at: datetime | None = None) -> float:
        age_h = ((at or self.now) - datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z")).total_seconds() / 3600
        return max(0.0, 1 - math.exp(-age_h / 30))  # ~95% del totale dopo 4 giorni

    def _day_values(self, day_start: datetime) -> dict[str, int]:
        """Metriche account del giorno = contributo dei contenuti attivi + base organica."""
        r = _rng(self.ig_user_id, day_start.date().isoformat())
        day_end = day_start + timedelta(days=1)
        reach = views = inter = likes = comments = saves = shares = pv = 0
        for m in self.media:
            frac = self._maturity(m, day_end) - self._maturity(m, day_start)
            if frac <= 0:
                continue
            f = m["_final"]
            reach += f["reach"] * frac * 0.8
            views += f["views"] * frac
            likes += f["likes"] * frac
            comments += f["comments"] * frac
            saves += f["saved"] * frac
            shares += f["shares"] * frac
            pv += f["profile_visits"] * frac
        weekday_boost = 1.1 if day_start.weekday() in (1, 3) else 1.0
        reach = int((reach + self.followers0 * 0.06) * weekday_boost * r.uniform(0.9, 1.1))
        views = int((views + self.followers0 * 0.15) * r.uniform(0.9, 1.1))
        inter = int(likes + comments + saves + shares)
        follows = int(10 + reach * 0.004 * r.uniform(0.6, 1.4))
        unfollows = int(r.uniform(3, 12))
        return {"views": views, "reach": reach, "total_interactions": inter, "accounts_engaged": int(inter * 0.7),
                "likes": int(likes), "comments": int(comments), "saves": int(saves), "shares": int(shares), "replies": int(r.uniform(0, 8)),
                "reposts": int(r.uniform(0, 5)), "profile_links_taps": int(r.uniform(5, 30)), "profile_views": int(pv + 40),
                "follows": follows, "unfollows": unfollows}

    def followers_at(self, when: datetime) -> int:
        tot = self.followers0
        d = (self.now - timedelta(days=150)).replace(hour=0, minute=0, second=0, microsecond=0)
        while d < when - timedelta(days=1):
            v = self._day_values(d)
            tot += v["follows"] - v["unfollows"]
            d += timedelta(days=1)
        return tot

    # ------------------------------------------------------------ HTTP
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _err(self, status, code, msg, sub=None):
        e = {"message": msg, "type": "OAuthException" if code == 190 else "IGApiException", "code": code, "fbtrace_id": "SIMTRACE"}
        if sub:
            e["error_subcode"] = sub
        return httpx.Response(status, json={"error": e})

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = urlparse(str(request.url))
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.calls.append(f"{request.method} {url.netloc}{url.path}?metric={q.get('metric', '')}")
        if url.netloc.startswith("cdn."):
            idx = int(url.path.strip("/").split(".")[0])
            return httpx.Response(200, content=_jpeg(self.media[idx]["_color"]), headers={"content-type": "image/jpeg"})
        if url.netloc == "api.instagram.com" and url.path == "/oauth/access_token":
            form = parse_qs(request.content.decode())
            if form.get("code", [""])[0].startswith("BAD"):
                return httpx.Response(400, json={"error_type": "OAuthException", "code": 400, "error_message": "Invalid authorization code"})
            return httpx.Response(200, json={"data": [{"access_token": "SIMSHORT_" + form["code"][0], "user_id": self.ig_user_id,
                                                       "permissions": "instagram_business_basic,instagram_business_manage_insights"}]})
        path = url.path.split("/")[1:]
        if path and path[0].startswith("v") and path[0][1:2].isdigit():
            path = path[1:]
        token = q.get("access_token", "")
        if token in self.revoked_tokens or token.startswith("EXPIRED"):
            return self._err(400, 190, "Error validating access token: Session has expired.", 463)
        if path == ["access_token"]:
            return httpx.Response(200, json={"access_token": "SIMLONG_" + token[-8:], "token_type": "bearer", "expires_in": 5183944})
        if path == ["refresh_access_token"]:
            return httpx.Response(200, json={"access_token": "SIMLONG_R" + token[-6:], "token_type": "bearer", "expires_in": 5183944})
        if token.startswith("SYSU"):  # token di System User (Facebook Login / Business Manager)
            if path == ["me"]:
                return httpx.Response(200, json={"id": "61550000000001", "name": "Alchimia Report Bot"})
            if path == ["me", "permissions"]:
                granted = ["instagram_basic", "instagram_manage_insights", "pages_show_list", "pages_read_engagement", "business_management"]
                if token.startswith("SYSU_NOINSIGHTS"):
                    granted.remove("instagram_manage_insights")
                return httpx.Response(200, json={"data": [{"permission": p_, "status": "granted"} for p_ in granted]})
            if path == ["me", "accounts"]:
                pages = [{"id": "1029384756", "name": "Demo Skin Lab", "instagram_business_account": {
                             "id": self.ig_user_id, "username": self.username, "name": "Demo Skin Lab",
                             "profile_picture_url": "", "followers_count": self.followers_at(self.now), "media_count": len(self.media)}},
                         {"id": "5647382910", "name": "Pagina senza Instagram"}]
                if token.startswith("SYSU_EMPTY"):
                    pages = pages[1:]
                return httpx.Response(200, json={"data": pages, "paging": {"cursors": {"after": "x"}}})
            if path == [self.ig_user_id]:
                return httpx.Response(200, json={"id": self.ig_user_id, "username": self.username, "name": "Demo Skin Lab",
                                                 "profile_picture_url": "", "followers_count": self.followers_at(self.now),
                                                 "follows_count": 312, "media_count": len(self.media)})
        if path == ["me"]:
            return httpx.Response(200, json={"id": "app_scoped_1", "user_id": self.ig_user_id, "username": self.username,
                                             "name": "Demo Skin Lab", "account_type": "BUSINESS",
                                             "profile_picture_url": "", "followers_count": self.followers_at(self.now),
                                             "follows_count": 312, "media_count": len(self.media)})
        if len(path) == 2 and path[0] == self.ig_user_id and path[1] == "media":
            return self._media_page(q)
        if len(path) == 2 and path[0] == self.ig_user_id and path[1] == "stories":
            return httpx.Response(200, json={"data": []})
        if len(path) == 2 and path[0] == self.ig_user_id and path[1] == "insights":
            return self._user_insights(q)
        if len(path) == 2 and path[1] == "insights":
            return self._media_insights(path[0], q)
        return self._err(400, 100, "Unsupported get request.", 33)

    def _media_page(self, q):
        items = sorted(self.media, key=lambda m: m["timestamp"], reverse=True)
        after = int(q.get("after", 0))
        limit = int(q.get("limit", 25))
        page = items[after:after + limit]
        data = []
        for m in page:
            idx = self.media.index(m)
            d = {k: v for k, v in m.items() if not k.startswith("_")}
            f = m["_final"]
            mat = self._maturity(m)
            d["like_count"], d["comments_count"] = int(f["likes"] * mat), int(f["comments"] * mat)
            if m["media_type"] == "VIDEO":
                d["thumbnail_url"] = f"https://cdn.sim/{idx}.jpg"
                d["media_url"] = f"https://cdn.sim/{idx}.mp4"
            elif m["media_type"] == "IMAGE":
                d["media_url"] = f"https://cdn.sim/{idx}.jpg"
            else:
                d["children"] = {"data": [{"id": f"{m['id']}{c}", "media_type": "IMAGE", "media_url": f"https://cdn.sim/{idx}.jpg"}
                                          for c in range(m["_children"])]}
            data.append(d)
        body = {"data": data, "paging": {"cursors": {"after": str(after + limit)}}}
        if after + limit < len(items):
            body["paging"]["next"] = f"https://graph.instagram.com/v25.0/{self.ig_user_id}/media?after={after + limit}&limit={limit}&fields={q.get('fields', '')}&access_token={q.get('access_token')}"
        return httpx.Response(200, json=body, headers={"x-app-usage": json.dumps({"call_count": 3, "total_cputime": 1, "total_time": 2})})

    def _user_insights(self, q):
        metrics = q.get("metric", "").split(",")
        bad = [m for m in metrics if m in self.unsupported_account or m in ("impressions", "website_clicks")]
        if bad:
            return self._err(400, 100, f"(#100) The value must be a valid insights metric: {bad[0]}")
        tz = ZoneInfo("America/Los_Angeles")
        if "since" not in q and metrics != ["follower_demographics"]:
            return self._err(400, 100, "(#100) since/until required")
        if metrics == ["follower_demographics"]:
            since = until = None
        else:
            since = datetime.fromtimestamp(int(q["since"]), tz)
        until = datetime.fromtimestamp(int(q["until"]), tz) if since else None
        if since and (until - since).days > 90:
            return self._err(400, 100, "(#100) The since and until range must be less than 90 days")
        data = []
        if metrics == ["follower_demographics"]:
            bd = q.get("breakdown", "country")
            vals = {"country": {"IT": 6200, "CH": 900, "DE": 400, "FR": 300, "US": 200},
                    "age": {"18-24": 1500, "25-34": 3600, "35-44": 2400, "45-54": 900, "55-64": 400},
                    "gender": {"F": 6900, "M": 1300, "U": 200}}[bd]
            return httpx.Response(200, json={"data": [{"name": "follower_demographics", "period": "lifetime", "total_value": {"breakdowns": [
                {"dimension_keys": [bd], "results": [{"dimension_values": [k], "value": v} for k, v in vals.items()]}]}}]})
        if "since" not in q:
            return self._err(400, 100, "(#100) since/until required")
        if metrics == ["follower_count"]:
            vals = []
            d = since
            while d < until:
                v = self._day_values(d)
                vals.append({"value": v["follows"], "end_time": (d + timedelta(days=1)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")})
                d += timedelta(days=1)
            return httpx.Response(200, json={"data": [{"name": "follower_count", "period": "day", "values": vals, "id": f"{self.ig_user_id}/insights/follower_count/day"}]})
        days = []
        d = since
        while d < until:
            days.append(self._day_values(d))
            d += timedelta(days=1)
        for m in metrics:
            if m == "follows_and_unfollows":
                f = sum(x["follows"] for x in days)
                u = sum(x["unfollows"] for x in days)
                data.append({"name": m, "period": "day", "total_value": {"value": f + u, "breakdowns": [
                    {"dimension_keys": ["follow_type"], "results": [{"dimension_values": ["FOLLOWER"], "value": f},
                                                                    {"dimension_values": ["NON_FOLLOWER"], "value": u}]}]}})
                continue
            total = sum(x[m] for x in days)
            if m in ("reach", "accounts_engaged") and len(days) > 1:
                total = int(total * (0.55 if len(days) > 20 else 0.7))  # deduplicazione sul periodo
            data.append({"name": m, "period": "day", "title": m, "total_value": {"value": total}, "id": f"{self.ig_user_id}/insights/{m}/day"})
        return httpx.Response(200, json={"data": data})

    def _media_insights(self, media_id, q):
        m = next((x for x in self.media if x["id"] == media_id), None)
        if m is None:
            return self._err(400, 100, "Object does not exist", 33)
        metrics = q.get("metric", "").split(",")
        is_reel = m["media_product_type"] == "REELS"
        for x in metrics:
            if x in ("impressions", "plays", "video_views") or (is_reel and x in ("profile_visits", "follows", "profile_activity")) \
                    or (not is_reel and x.startswith("ig_reels")):
                return self._err(400, 100, f"(#100) The Media Insights API does not support the {x} metric for this media product type.")
        f = m["_final"]
        mat = self._maturity(m)
        vals = {"reach": f["reach"], "views": f["views"], "likes": f["likes"], "comments": f["comments"], "saved": f["saved"],
                "shares": f["shares"], "profile_visits": f["profile_visits"], "follows": f["follows"],
                "ig_reels_avg_watch_time": f["avg_watch"], "ig_reels_video_view_total_time": f["avg_watch"] * f["views"]}
        vals["total_interactions"] = f["likes"] + f["comments"] + f["saved"] + f["shares"]
        data = []
        for x in metrics:
            if x == "profile_activity":
                b = int(f["bio"] * mat)
                data.append({"name": x, "period": "lifetime", "total_value": {"value": b + 2, "breakdowns": [
                    {"dimension_keys": ["action_type"], "results": [{"dimension_values": ["BIO_LINK_CLICKED"], "value": b},
                                                                    {"dimension_values": ["DIRECTION"], "value": 2}]}]}})
            else:
                v = vals[x] if x == "ig_reels_avg_watch_time" else int(vals[x] * mat)
                data.append({"name": x, "period": "lifetime", "values": [{"value": v}], "id": f"{media_id}/insights/{x}/lifetime"})
        return httpx.Response(200, json={"data": data})
