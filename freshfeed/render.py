"""Rendering: today.html, latest.json.

The page is static and server-less: every control is a progressive enhancement.
Without JavaScript it is still a complete, readable list of links; the grid
toggle, filter, sort, copy buttons and keyboard navigation only appear once the
script has run. Nothing here writes to the database.
"""

from __future__ import annotations

import html
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .select import Pick, Selection


def _age(published: str | None, now: datetime) -> str:
    if not published:
        return ""
    try:
        dt = datetime.fromisoformat(published.replace("Z", "+00:00"))
    except ValueError:
        return ""
    delta = now - dt
    hours = delta.total_seconds() / 3600
    if hours < 1:
        return f"{int(delta.total_seconds() // 60)}m"
    if hours < 48:
        return f"{int(hours)}h"
    return f"{int(hours // 24)}d"


def _views(n: int | None) -> str:
    if not n:
        return ""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M views"
    if n >= 1_000:
        return f"{n / 1_000:.0f}K views"
    return f"{n} views"


def _dur(seconds: int | None) -> str:
    if not seconds or seconds <= 0:
        return ""
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _runtime(items: list[Pick]) -> str:
    """Total of the *known* durations, with the count it is based on."""
    known = [p.duration_s for p in items if p.duration_s]
    if not known:
        return ""
    total = sum(known)
    hours, rest = divmod(total, 3600)
    minutes = rest // 60
    if hours:
        text = f"{hours} h {minutes:02d} min"
    else:
        text = f"{minutes} min"
    if len(known) < len(items):
        return f"&#931; {text} known ({len(known)}/{len(items)} timed)"
    return f"&#931; {text}"


def _health(conn: sqlite3.Connection) -> list[str]:
    since = (
        (datetime.now(timezone.utc) - timedelta(days=3))
        .replace(microsecond=0)
        .isoformat()
    )
    rows = conn.execute(
        """
        SELECT source, MAX(ts) AS last_ts, SUM(CASE WHEN error IS NULL THEN 1 ELSE 0 END) AS ok,
               SUM(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END) AS failed
          FROM runs
         WHERE ts >= ?
         GROUP BY source
         ORDER BY source
        """,
        (since,),
    ).fetchall()
    out = []
    for r in rows:
        status = "ok" if (r["failed"] or 0) == 0 else f"{r['failed']} failed"
        out.append(f"{r['source']}: {status}")
    return out


CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
/* Author display rules below would otherwise beat the UA [hidden] rule, so
   filtering would change only the count and leave cards on screen. */
[hidden] { display: none !important; }
body { margin: 0; padding: 24px 20px 64px; background: #14161a; color: #e6e8eb;
       font: 15px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
main { max-width: 1120px; margin: 0 auto; }
h1 { font-size: 20px; margin: 0 0 4px; font-weight: 600; }
.meta { color: #9aa3ad; font-size: 13px; margin-bottom: 4px; }
.warn { border-left: 3px solid #d9a441; background: #241f14; color: #f0d9a8;
        padding: 8px 12px; margin: 12px 0; font-size: 13px; border-radius: 4px; }

/* Controls exist in the HTML but stay hidden until the script marks <html>. */
.js-only { display: none; }
.js .js-only { display: inline-flex; }
.controls { position: sticky; top: 0; z-index: 3; gap: 8px; flex-wrap: wrap;
            align-items: center; padding: 10px 0; margin: 14px 0 6px;
            background: #14161a; border-bottom: 1px solid #242a31; }
.controls input[type=search], .controls select, .controls button {
  font: inherit; font-size: 13px; color: #e6e8eb; background: #1b1f25;
  border: 1px solid #2c333c; border-radius: 6px; padding: 6px 10px; }
.controls input[type=search] { min-width: 220px; }
.controls button { cursor: pointer; }
.controls button:hover, .controls select:hover { border-color: #3c4550; }
.status { color: #7f8892; font-size: 12px; }

ul { list-style: none; padding: 0; margin: 16px 0 0; }
li { display: flex; gap: 14px; padding: 14px 0; border-top: 1px solid #242a31;
     align-items: flex-start; }
li:first-child { border-top: 0; }
li.active { outline: 2px solid #3f6fd8; outline-offset: 4px; border-radius: 6px; }
.thumb { position: relative; flex: none; }
.thumb a { display: block; }
img { width: 168px; height: 94px; object-fit: cover; border-radius: 6px;
      background: #0b0d10; display: block; }
.dur { position: absolute; right: 4px; bottom: 4px; background: #000c;
       color: #fff; font-size: 11px; padding: 1px 5px; border-radius: 3px; }
.body { min-width: 0; }
.title { font-size: 15px; font-weight: 600; margin: 0 0 4px; }
.title a { color: #e6e8eb; text-decoration: none; }
.title a:hover { text-decoration: underline; }
.sub { color: #9aa3ad; font-size: 13px; }
.sub .chan { color: #c8cdd3; }
.tags { margin-top: 6px; font-size: 12px; color: #7f8892; display: flex;
        flex-wrap: wrap; gap: 6px; }
.chip { background: #1b1f25; border: 1px solid #2a313a; border-radius: 999px;
        padding: 1px 8px; }
.chip.lang { border-color: #33507a; color: #a8c6f0; }
.hist { color: #6f7780; font-size: 12px; margin-top: 4px; }
.links { margin-top: 6px; font-size: 12px; }
.links a, .links button { color: #6ea8fe; background: none; border: 0;
                          padding: 0; margin-right: 12px; font: inherit;
                          font-size: 12px; cursor: pointer; }
.links button:hover, .links a:hover { text-decoration: underline; }
.vote { font-size: 13px; padding: 0 2px; opacity: .55; }
.vote:hover { opacity: 1; }
.vote[data-sent] { opacity: 1; font-weight: 700; }
.vote-status { margin-left: 8px; font-size: 12px; }
.vote-status[data-kind="ok"] { color: #6ee7a0; }
.vote-status[data-kind="bad"] { color: #ff8a8a; }
.vote-status[data-kind="pending"] { color: #9aa4ae; }
#settings { margin: 12px 0 0; font-size: 13px; display: block; }
.knobs label.pair { flex-direction: row; align-items: center; gap: 6px; flex-wrap: wrap; }
.knobs label.pair input { width: 80px; }
.knobs .dash { color: #9aa4ae; }
#settings summary { cursor: pointer; color: #6ea8fe; width: max-content; }
.knobs { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
         gap: 8px 16px; margin: 10px 0 6px; }
.knobs label { display: flex; flex-direction: column; gap: 3px; color: #9aa4ae; }
.knobs input { width: 100%; padding: 4px 6px; border-radius: 5px;
               border: 1px solid #2b3239; background: #12161a; color: #e6e8eb; }
.knob-note { color: #9aa4ae; margin: 4px 0 0; }
#knob-status { margin-left: 6px; }
#knob-status[data-kind="ok"] { color: #6ee7a0; }
#knob-status[data-kind="bad"] { color: #ff8a8a; }
#knob-status[data-kind="pending"] { color: #9aa4ae; }
footer { margin-top: 36px; color: #6f7780; font-size: 12px; }

/* Grid view: one card per item, chosen by the script. */
body[data-view="grid"] ul { display: grid; gap: 16px;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); }
body[data-view="grid"] li { display: block; padding: 10px; border: 1px solid #242a31;
  border-radius: 10px; }
body[data-view="grid"] .thumb { margin-bottom: 8px; }
body[data-view="grid"] img { width: 100%; height: auto; aspect-ratio: 16 / 9; }
"""

JS = """
(function () {
  "use strict";
  var root = document.documentElement;
  root.classList.add("js");
  var body = document.body;
  var feed = document.getElementById("feed");
  var items = Array.prototype.slice.call(feed.querySelectorAll("li"));
  var q = document.getElementById("q");
  var sort = document.getElementById("sort");
  var viewBtn = document.getElementById("view");
  var copyAll = document.getElementById("copyall");
  var status = document.getElementById("status");
  var order = items.map(function (el, i) { el.dataset.index = i; return el; });

  function say(msg) { status.textContent = msg; }

  function store(key, value) {
    try { localStorage.setItem(key, value); } catch (e) { /* private mode */ }
  }
  function load(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }

  function setView(mode) {
    body.setAttribute("data-view", mode);
    viewBtn.textContent = mode === "grid" ? "list" : "grid";
    viewBtn.setAttribute("aria-pressed", mode === "grid" ? "true" : "false");
    store("ff-view", mode);
  }
  setView(load("ff-view") === "grid" ? "grid" : "list");
  viewBtn.addEventListener("click", function () {
    setView(body.getAttribute("data-view") === "grid" ? "list" : "grid");
  });

  function apply() {
    var needle = (q.value || "").toLowerCase().trim();
    var shown = 0;
    items.forEach(function (el) {
      var hay = (el.dataset.title + " " + el.dataset.channel).toLowerCase();
      var hit = !needle || hay.indexOf(needle) !== -1;
      el.hidden = !hit;
      if (hit) { shown += 1; }
    });
    var key = sort.value;
    var sorted = order.slice();
    if (key === "new") {
      sorted.sort(function (a, b) {
        return (b.dataset.published || "").localeCompare(a.dataset.published || "");
      });
    } else if (key === "views") {
      sorted.sort(function (a, b) {
        return (Number(b.dataset.views) || 0) - (Number(a.dataset.views) || 0);
      });
    } else if (key === "channel") {
      sorted.sort(function (a, b) {
        return (a.dataset.channel || "").localeCompare(b.dataset.channel || "");
      });
    } else {
      sorted.sort(function (a, b) {
        return Number(a.dataset.index) - Number(b.dataset.index);
      });
    }
    sorted.forEach(function (el) { feed.appendChild(el); });
    // The active row may have just been filtered away.
    if (active >= 0 && items[active] && items[active].hidden) {
      items[active].classList.remove("active");
      active = -1;
    }
    say(shown + " of " + items.length + " shown");
  }
  q.addEventListener("input", apply);
  sort.addEventListener("change", function () {
    store("ff-sort", sort.value);
    apply();
  });
  var savedSort = load("ff-sort");
  if (savedSort) {
    for (var i = 0; i < sort.options.length; i += 1) {
      if (sort.options[i].value === savedSort) { sort.value = savedSort; }
    }
  }
  apply();

  function copied(ok) {
    say(ok ? "copied" : "copy blocked - select the link manually");
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(
        function () { copied(true); },
        function () { copied(false); }
      );
      return;
    }
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(area);
    copied(ok);
  }

  feed.addEventListener("click", function (ev) {
    var btn = ev.target.closest("button.copy");
    if (!btn) { return; }
    ev.preventDefault();
    copyText(btn.dataset.url);
  });
  copyAll.addEventListener("click", function () {
    var urls = order.filter(function (el) { return !el.hidden; })
                    .map(function (el) { return el.dataset.url; });
    copyText(urls.join("\\n"));
  });

  // Keyboard: j/k move, Enter opens, / searches. Never hijack typing.
  var active = -1;
  function visible() {
    // DOM order, so j/k follow the current sort, not the feed order.
    return Array.prototype.slice.call(feed.querySelectorAll("li"))
                .filter(function (el) { return !el.hidden; });
  }
  function focusItem(n) {
    var list = visible();
    if (!list.length) { return; }
    if (active >= 0 && items[active]) { items[active].classList.remove("active"); }
    n = Math.max(0, Math.min(list.length - 1, n));
    active = items.indexOf(list[n]);
    list[n].classList.add("active");
    list[n].scrollIntoView({ block: "nearest" });
  }
  document.addEventListener("keydown", function (ev) {
    // Never hijack typing or a focused control (button, link, summary).
    var tag = (ev.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "select" || tag === "textarea") { return; }
    if (ev.target.closest && ev.target.closest("button, a, summary")) { return; }
    if (ev.ctrlKey || ev.altKey || ev.metaKey) { return; }
    var list = visible();
    var pos = active >= 0 ? list.indexOf(items[active]) : -1;
    if (ev.key === "j") { ev.preventDefault(); focusItem(pos + 1); }
    else if (ev.key === "k") { ev.preventDefault(); focusItem(pos < 1 ? 0 : pos - 1); }
    else if (ev.key === "Enter" && active >= 0) {
      ev.preventDefault();
      // Use the item's own anchor so Enter behaves exactly like a click
      // (data-url is the clean link and would lose autoplay).
      var a = items[active].querySelector(".title a");
      if (a) { window.open(a.href, "_blank", "noopener"); }
    } else if (ev.key === "/") {
      ev.preventDefault();
      q.focus();
    }
  });
})();

// Settings panel. Only live when the page came from the local server, because
// writes need the token. Each change is saved straight away and says so; a
// rejected value is shown with the server's reason instead of being swallowed.
(function () {
  var token = document.body.dataset.feedbackToken;
  var panel = document.getElementById("settings");
  if (!panel) { return; }
  if (!token) { panel.hidden = true; return; }
  panel.hidden = false;
  var status = document.getElementById("knob-status");
  function say(text, kind) {
    if (!status) { return; }
    status.textContent = text;
    status.setAttribute("data-kind", kind);
  }
  function inputs(name) {
    return Array.prototype.filter.call(
      panel.querySelectorAll("[data-knob]"),
      function (el) { return el.dataset.knob === name; }
    );
  }
  fetch("/api/knobs", { headers: { "X-FreshFeed-Token": token } })
    .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
    .then(function (data) {
      Object.keys(data.knobs).forEach(function (name) {
        var value = data.knobs[name];
        inputs(name).forEach(function (el) {
          if (Array.isArray(value)) {
            el.value = el.dataset.pair === "hi" ? value[1] : value[0];
          } else {
            el.value = value;
          }
        });
      });
    })
    .catch(function () { say("could not load current values", "bad"); });

  function save(name, value) {
    say("saving\u2026", "pending");
    fetch("/api/knob", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-FreshFeed-Token": token },
      body: JSON.stringify({ name: name, value: value })
    }).then(function (r) {
      return r.json().then(function (body) {
        return r.ok ? body : Promise.reject(body.error || r.status);
      });
    }).then(function (body) {
      say(name + " = " + JSON.stringify(body.value) + " saved (next run)", "ok");
    }).catch(function (err) {
      say("NOT saved: " + err, "bad");
    });
  }

  panel.addEventListener("change", function (ev) {
    var input = ev.target;
    if (!input || !input.dataset || !input.dataset.knob) { return; }
    var name = input.dataset.knob;
    if (name === "bands.depth_clamp") {
      var pair = inputs(name);
      save(name, [parseFloat(pair[0].value), parseFloat(pair[1].value)]);
    } else {
      save(name, parseInt(input.value, 10));
    }
  });
})();

// Votes are only live when the page came from the local server: the server
// injects data-feedback-token on <body>. A file:// copy cannot record anything.
// Every click must say in words whether it was saved — a changed glyph is not
// feedback.
(function () {
  var token = document.body.dataset.feedbackToken;
  var items = Array.prototype.slice.call(document.querySelectorAll("#feed li"));
  function statusOf(btn) {
    var row = btn.closest("li");
    return row ? row.querySelector("[data-vote-status]") : null;
  }
  function say(btn, text, kind) {
    var el = statusOf(btn);
    if (!el) { return; }
    el.textContent = text;
    el.hidden = false;
    el.setAttribute("data-kind", kind);
  }
  function mark(btn, verdict) {
    var row = btn.closest("li");
    if (!row) { return; }
    Array.prototype.forEach.call(row.querySelectorAll("[data-vote]"), function (b) {
      b.removeAttribute("data-sent");
    });
    btn.setAttribute("data-sent", "");
    row.setAttribute("data-verdict", verdict);
  }
  if (!token) {
    var note = document.getElementById("vote-hint");
    if (note) { note.hidden = false; }
    Array.prototype.forEach.call(document.querySelectorAll("[data-vote]"), function (b) {
      b.disabled = true;
      b.title = "Votes need the local server: run `freshfeed serve`";
    });
    return;
  }
  var live = document.getElementById("vote-live");
  if (live) { live.hidden = false; }

  // Show what is already recorded, so the page never looks like it forgot.
  fetch("/api/feedback", { headers: { "X-FreshFeed-Token": token } })
    .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
    .then(function (data) {
      items.forEach(function (row) {
        var btn = row.querySelector('[data-vote="' + data.verdicts[row.dataset.video] + '"]');
        if (!btn) { return; }
        mark(btn, btn.dataset.vote);
        say(btn, btn.dataset.vote === "up"
          ? "Saved: more from this channel"
          : "Saved: less like this", "ok");
      });
    })
    .catch(function () {
      var banner = document.getElementById("vote-error");
      if (banner) { banner.hidden = false; }
    });

  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest ? ev.target.closest("[data-vote]") : null;
    if (!btn) { return; }
    ev.preventDefault();
    var verdict = btn.dataset.vote;
    var body = JSON.stringify({ video_id: btn.dataset.video, verdict: verdict });
    say(btn, "Saving\u2026", "pending");
    fetch("/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-FreshFeed-Token": token },
      body: body
    }).then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
      .then(function () {
        mark(btn, verdict);
        say(btn, verdict === "up"
          ? "Saved: more from this channel"
          : "Saved: less like this", "ok");
        var banner = document.getElementById("vote-error");
        if (banner) { banner.hidden = true; }
      })
      .catch(function () {
        say(btn, "NOT saved \u2014 the vote server is not answering. Close this tab and open FreshFeed from the shortcut.", "bad");
        var banner = document.getElementById("vote-error");
        if (banner) { banner.hidden = false; }
      });
  });
})();
"""


def _hist(p: Pick, now: datetime) -> str:
    """Channel history from the imported Takeout export (not live watches)."""
    count = p.channel_watch_count or 0
    if count <= 0:
        return "imported history: none"
    age = _age(p.channel_last_watched_at, now) if p.channel_last_watched_at else ""
    tail = f", last {age} ago" if age else ""
    return f"imported history: watched {count}&times;{tail}"


def render_html(
    conn: sqlite3.Connection,
    selection: Selection,
    out: Path,
    now: datetime,
    lookback_days: int = 90,
) -> None:
    rows = []
    for p in selection.items:
        vid = html.escape(p.video_id, quote=True)
        title = html.escape(p.title)
        channel = html.escape(p.channel_name or p.channel_id)
        thumb = f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"
        # Clean URL for copy-link, the m3u and Haruna; the page anchors add
        # autoplay so one click starts playback instead of landing paused.
        watch = f"https://youtu.be/{vid}"
        play = f"https://www.youtube.com/watch?v={vid}&amp;autoplay=1"
        duration = _dur(p.duration_s)
        dur_badge = f'<span class="dur">{duration}</span>' if duration else ""
        chips = [f'<span class="chip">pool {html.escape(p.pool)}</span>']
        if p.band:
            chips.append(f'<span class="chip">{html.escape(p.band)}</span>')
        if p.bucket and p.bucket != "unassigned":
            chips.append(f'<span class="chip">{html.escape(p.bucket)}</span>')
        if p.source:
            chips.append(
                f'<span class="chip" title="how it was found">{html.escape(p.source)}</span>'
            )
        if p.affinity is not None:
            chips.append(
                '<span class="chip" title="title/history similarity, not a probability">'
                f"match {p.affinity:.2f}</span>"
            )
        if p.lang:
            chips.insert(
                0,
                '<span class="chip lang" title="audio language, verified with yt-dlp">'
                f"{html.escape(p.lang)}</span>",
            )
        sub = f'<span class="chan" dir="auto"><bdi>{channel}</bdi></span>'
        age = _age(p.published_at, now)
        if age:
            sub += f" &middot; {age} ago"
        views = _views(p.views)
        if views:
            sub += f" &middot; {views}"
        rows.append(
            f"""<li data-video="{vid}" data-title="{html.escape(p.title, quote=True)}" data-channel="{html.escape(p.channel_name or p.channel_id, quote=True)}" data-views="{p.views or 0}" data-published="{html.escape(p.published_at or "", quote=True)}" data-url="https://youtu.be/{vid}">
  <div class="thumb"><a href="{play}" target="_blank" rel="noopener noreferrer"><img src="{thumb}" alt="" loading="lazy"></a>{dur_badge}</div>
  <div class="body">
    <p class="title" dir="auto"><a href="{play}" target="_blank" rel="noopener noreferrer">{title}</a></p>
    <div class="sub">{sub}</div>
    <div class="tags">{"".join(chips)}</div>
    <div class="hist">{_hist(p, now)}</div>
    <div class="links"><a href="{play}" target="_blank" rel="noopener noreferrer">watch</a><button class="copy js-only" type="button" data-url="https://youtu.be/{vid}">copy link</button><button class="vote js-only" type="button" data-vote="up" data-video="{vid}" title="more from this channel">&#128077;</button><button class="vote js-only" type="button" data-vote="down" data-video="{vid}" title="not this one; the channel is muted only after several">&#128078;</button><span class="vote-status" data-vote-status hidden></span></div>
  </div>
</li>"""
        )

    warns = "".join(
        f'<div class="warn">{html.escape(w)}</div>' for w in selection.warnings
    )
    health_list = _health(conn)
    health = (
        f'<div class="meta">{" &middot; ".join(html.escape(h) for h in health_list)}</div>'
        if health_list
        else ""
    )
    runtime = _runtime(selection.items)
    runtime_meta = (
        f'<div class="meta">{runtime} of video &middot; '
        "next run 09:00&ndash;09:10 (catch-up if the machine was off)</div>"
        if runtime
        else '<div class="meta">next run 09:00&ndash;09:10 (catch-up if the machine was off)</div>'
    )
    doc = f"""<!doctype html>
<html lang="en" class="nojs"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark">
<title>FreshFeed — {now:%Y-%m-%d}</title>
<style>{CSS}</style></head>
<body data-view="list" data-feedback-token=""><main>
<header>
<h1>FreshFeed</h1>
<div class="meta">{now:%A %d %B %Y, %H:%M} &middot; {len(selection.items)} items
 &middot; {selection.pool_a_used} from never-watched channels ({selection.pool_a_share:.0%})</div>
{runtime_meta}
{health}
</header>
{warns}
<div class="warn" id="vote-hint" hidden>Votes are off: this page was opened as a file. Run <code>freshfeed serve</code> — the FreshFeed shortcut now does that — and click a title there.</div>
<div class="warn" id="vote-error" hidden>Votes are not reaching the local server. Close this tab and open FreshFeed from the shortcut; each click says "Saved:" when it worked.</div>
<div class="meta" id="vote-live" hidden>votes live &mdash; every click confirms below the item</div>
<div class="controls js-only">
  <input id="q" type="search" placeholder="filter title or channel" aria-label="Filter items">
  <select id="sort" aria-label="Sort items">
    <option value="feed">feed order</option>
    <option value="new">newest first</option>
    <option value="views">most viewed</option>
    <option value="channel">by channel</option>
  </select>
  <button id="view" type="button" aria-pressed="false">grid</button>
  <button id="copyall" type="button">copy all links</button>
  <span id="status" class="status" role="status" aria-live="polite"></span>
</div>
<details id="settings" class="js-only" hidden>
  <summary>settings</summary>
  <div class="knobs">
    <label>items per day
      <input type="number" min="1" max="200" data-knob="general.target_items"></label>
    <label>max per channel
      <input type="number" min="1" max="20" data-knob="general.max_per_channel"></label>
    <label>depth
      <input type="number" min="0" max="200" data-knob="bands.depth"></label>
    <label>adjacent
      <input type="number" min="0" max="200" data-knob="bands.adjacent"></label>
    <label>novel
      <input type="number" min="0" max="200" data-knob="bands.novel"></label>
    <label>discovery floor
      <input type="number" min="0" max="100" data-knob="bands.discovery_floor"></label>
    <label class="pair">strictness clamp
      <input type="number" step="0.05" min="0" max="1" data-knob="bands.depth_clamp" data-pair="lo">
      <span class="dash">&ndash;</span>
      <input type="number" step="0.05" min="0" max="1" data-knob="bands.depth_clamp" data-pair="hi"></label>
  </div>
  <p class="knob-note">Changes are saved immediately and apply to the next run.
    <code>freshfeed knobs --reset NAME</code> restores the config file value.
    <span id="knob-status" data-kind=""></span></p>
</details>

<ul id="feed">{"".join(rows)}</ul>
<footer>pool A = no watch in {lookback_days} days or never watched.
 "Imported history" comes from the Google Takeout export, not live tracking.
 Seen here once, clicked or not, it is never offered again.
 Dismiss anything else: <code>freshfeed dismiss &lt;video-id&gt;</code>.
 Keyboard: <kbd>j</kbd>/<kbd>k</kbd> move, <kbd>Enter</kbd> opens, <kbd>/</kbd> filters.
</footer>
</main><script>{JS}</script></body></html>
"""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8")


def render_json(selection: Selection, out: Path, now: datetime) -> None:
    payload = {
        "generated_at": now.isoformat(),
        "pool_a_used": selection.pool_a_used,
        "pool_a_available": selection.pool_a_available,
        "pool_b_available": selection.pool_b_available,
        "warnings": selection.warnings,
        "items": [
            {
                "video_id": p.video_id,
                "channel_id": p.channel_id,
                "channel": p.channel_name,
                "title": p.title,
                "published_at": p.published_at,
                "views": p.views,
                "duration_s": p.duration_s,
                "lang": p.lang,
                "bucket": p.bucket,
                "band": p.band,
                "source": p.source,
                "pool": p.pool,
                "url": f"https://youtu.be/{p.video_id}",
            }
            for p in selection.items
        ],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
