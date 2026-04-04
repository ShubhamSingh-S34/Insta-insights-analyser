# ============================================================
#  Instagram Reels Insights Analyser
#  Token-based approach — paste your Instagram token in config.py
# ============================================================

from flask import Flask, render_template, jsonify, request
import requests

app = Flask(__name__)

try:
    from config import APP_ID, APP_SECRET, ACCESS_TOKEN
except ImportError:
    APP_ID = APP_SECRET = ACCESS_TOKEN = ""

# Instagram Graph API (for Instagram User Access Tokens)
IG_URL = "https://graph.instagram.com/v21.0"


# ── Helper: parse metric value ────────────────────────────────
def parse_metric_value(m):
    if "value" in m and not isinstance(m["value"], dict):
        return m["value"]
    vals = m.get("values", [])
    if vals:
        v = vals[0].get("value", 0)
        return v if isinstance(v, (int, float)) else 0
    return 0


# ── Helper: fetch insights for one reel ───────────────────────
def fetch_reel_insights(media_id, token):
    metrics = {}

    # Request metrics in separate groups — some may not be supported for all media types
    metric_groups = [
        # Group 1: Core metrics — always available
        "views,reach,likes,comments,shares,saved,total_interactions",
        # Group 2: Reels watch-time metrics
        "ig_reels_avg_watch_time,ig_reels_video_view_total_time,reels_skip_rate",
        # Group 3: Optional engagement extras
        "clips_replays_count,follows,profile_visits",
    ]

    for group in metric_groups:
        resp = requests.get(
            f"{IG_URL}/{media_id}/insights",
            params={"metric": group, "period": "lifetime", "access_token": token},
            timeout=15,
        ).json()
        print(f"[DEBUG] insights group '{group[:30]}': {'OK' if 'data' in resp else resp.get('error',{}).get('message','?')[:80]}")
        if "data" in resp:
            for m in resp["data"]:
                metrics[m["name"]] = parse_metric_value(m)

    media_info = requests.get(
        f"{IG_URL}/{media_id}",
        params={"fields": "id,caption,timestamp,thumbnail_url,media_url,permalink,like_count,comments_count,video_duration,duration",
                "access_token": token},
        timeout=15,
    ).json()
    print(f"[DEBUG] media_info keys: {list(media_info.keys())}")

    # Normalise duration field — API may return video_duration or duration
    if "video_duration" not in media_info and "duration" in media_info:
        media_info["video_duration"] = media_info["duration"]

    # video_duration is only returned by Meta API for certain account types
    # Do NOT estimate it — show N/A if not available
    if "video_duration" not in media_info:
        media_info["video_duration"] = None
    media_info["duration_estimated"] = False

    avg_ms = metrics.get("ig_reels_avg_watch_time", 0)
    if avg_ms:
        metrics["avg_watch_seconds"] = round(avg_ms / 1000, 1)

    # "views" is the correct key returned by Instagram API (not "plays")
    # Expose as both so frontend can use either
    if "views" in metrics and "plays" not in metrics:
        metrics["plays"] = metrics["views"]

    likes    = metrics.get("likes",    media_info.get("like_count",    0))
    comments = metrics.get("comments", media_info.get("comments_count", 0))
    shares   = metrics.get("shares",   0)
    saves    = metrics.get("saved",    0)
    reach    = metrics.get("reach",    0)

    metrics["likes"]    = likes
    metrics["comments"] = comments
    metrics["saves"]    = saves
    metrics["total_engagement"] = likes + comments + shares + saves
    if reach > 0:
        metrics["engagement_rate"] = round(((likes + comments + shares + saves) / reach) * 100, 2)

    print(f"[DEBUG] final metrics keys: {list(metrics.keys())}")
    return metrics, media_info


# ════════════════════════════════════════════════════════════
#  Routes
# ════════════════════════════════════════════════════════════

@app.route("/")
def index():
    token_set = bool(ACCESS_TOKEN and ACCESS_TOKEN != "PASTE_YOUR_TOKEN_HERE")
    return render_template("index.html", token_set=token_set)


@app.route("/api/me")
def api_me():
    if not ACCESS_TOKEN:
        return jsonify({"error": "No token set in config.py"}), 401

    # Use Instagram Graph API directly (for Instagram User Access Tokens)
    resp = requests.get(
        f"{IG_URL}/me",
        params={
            "fields": "id,username,name,profile_picture_url,followers_count,media_count",
            "access_token": ACCESS_TOKEN,
        },
        timeout=15,
    ).json()

    print("\n[DEBUG] /me response:", resp, "\n")

    if "error" in resp:
        err = resp["error"]
        print(f"[DEBUG] API error: {err}")
        return jsonify({"error": err.get("message", "Token error"), "detail": err}), 400

    ig_id = resp.get("id")
    if not ig_id:
        return jsonify({"error": "Could not get Instagram user ID from token"}), 400

    return jsonify({
        "username":    resp.get("username", ""),
        "name":        resp.get("name", ""),
        "followers":   resp.get("followers_count", 0),
        "profile_pic": resp.get("profile_picture_url", ""),
        "ig_id":       ig_id,
        "page_token":  ACCESS_TOKEN,
    })


@app.route("/api/reels")
def api_reels():
    ig_id      = request.args.get("ig_id")
    page_token = request.args.get("page_token") or ACCESS_TOKEN

    if not ig_id:
        return jsonify({"error": "Missing ig_id"}), 400

    all_reels = []
    after = None

    while len(all_reels) < 200:
        params = {
            "fields":       "id,media_type,caption,timestamp,thumbnail_url,permalink",
            "access_token": page_token,
            "limit":        50,
        }
        if after:
            params["after"] = after

        # Use /me/media with the token directly (works for Instagram User tokens)
        data = requests.get(f"{IG_URL}/me/media", params=params, timeout=15).json()

        print(f"[DEBUG] media response (first 200 chars):", str(data)[:200])

        if "error" in data:
            return jsonify({"error": data["error"].get("message", "API error"), "detail": data["error"]}), 400

        for item in data.get("data", []):
            if item.get("media_type") in ("VIDEO", "REEL"):
                cap = item.get("caption") or ""
                item["caption_short"] = (cap[:80] + "…") if len(cap) > 80 else cap
                all_reels.append(item)

        paging = data.get("paging", {})
        after  = paging.get("cursors", {}).get("after")
        if not paging.get("next") or not after:
            break

    return jsonify({"reels": all_reels, "count": len(all_reels)})


@app.route("/api/trends/<media_id>")
def api_trends(media_id):
    token = request.args.get("page_token") or ACCESS_TOKEN

    result = {}

    # Try different metric combinations for daily breakdown
    # Instagram Basic Display API supports limited metrics with period=day
    for metric_combo in [
        "views,reach",
        "impressions,reach",
        "plays,reach",
        "views",
        "reach",
    ]:
        resp = requests.get(
            f"{IG_URL}/{media_id}/insights",
            params={
                "metric": metric_combo,
                "period": "day",
                "access_token": token,
            },
            timeout=15,
        ).json()
        print(f"[DEBUG] trends ({metric_combo}) response: {str(resp)[:200]}")

        if "error" not in resp and "data" in resp and len(resp["data"]) > 0:
            for item in resp["data"]:
                name   = item.get("name")
                values = item.get("values", [])
                if values:
                    result[name] = [
                        {"date": v.get("end_time", "")[:10], "value": v.get("value", 0)}
                        for v in values
                    ]
            if result:
                break  # found working combination

    # Map any "views" or "impressions" key to "plays" for frontend consistency
    if "views" in result and "plays" not in result:
        result["plays"] = result.pop("views")
    if "impressions" in result and "plays" not in result:
        result["plays"] = result.pop("impressions")

    return jsonify(result)


@app.route("/api/insights/<media_id>")
def api_insights(media_id):
    page_token = request.args.get("page_token") or ACCESS_TOKEN
    metrics, media_info = fetch_reel_insights(media_id, page_token)
    return jsonify({"metrics": metrics, "media_info": media_info})


@app.route("/api/compare")
def api_compare():
    page_token = request.args.get("page_token") or ACCESS_TOKEN
    ids_param  = request.args.get("ids", "")
    media_ids  = [i.strip() for i in ids_param.split(",") if i.strip()]

    if len(media_ids) < 2:
        return jsonify({"error": "Provide at least 2 reel IDs"}), 400

    results = []
    for mid in media_ids[:3]:
        metrics, media_info = fetch_reel_insights(mid, page_token)
        results.append({"media_id": mid, "metrics": metrics, "media_info": media_info})

    return jsonify({"comparisons": results})


if __name__ == "__main__":
    print()
    print("=" * 55)
    print("   📱  Instagram Reels Insights Analyser")
    print("=" * 55)
    print("   🌐  Open your browser:")
    print("       http://localhost:5000")
    print("=" * 55)
    print()
    app.run(debug=True, port=5000)
