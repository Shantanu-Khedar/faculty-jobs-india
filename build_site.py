#!/usr/bin/env python3
"""Builds the website's data from the two daily checks.

Reads  notices.json (check on GitHub), india.json (check from India), sources.json,
       openings.json, watch.json, audit.json and site-config.json.
Writes data/jobs.json      every notice the site lists: both checks merged, duplicates folded
                           together, with the dates the site uses to say how long a post is open
       data/status.json    how each check went, failing sites, the monthly website check, history
       data/history.json   one line per day (kept 400 days)
       feed.xml            RSS feed of open posts, newest first (feed-mine.xml: the default view)
       deadlines.ics       calendar of last dates of open posts (deadlines-mine.ics: the default view)

With --watchdog it also opens a GitHub issue when a daily check stops running or mostly fails,
and closes it once the checks are back (GitHub emails the repository owner about the issue).
"""
import argparse
import copy
import datetime as dt
import email.utils
import json
import os
import re
import sys
import urllib.parse
from xml.sax.saxutils import escape

import check_notices as cn

HERE = os.path.dirname(os.path.abspath(__file__))
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
WATCH_TITLE = "Daily check needs attention"


def load(name, default=None):
    try:
        with open(os.path.join(HERE, name), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return default


def save(name, obj, pretty=False):
    path = os.path.join(HERE, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        if pretty:
            json.dump(obj, fh, ensure_ascii=False, indent=1)
        else:
            json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))


def write_text(name, text):
    with open(os.path.join(HERE, name), "w", encoding="utf-8") as fh:
        fh.write(text)


# ---------------------------------------------------------------- who runs the institution
SELF_FIN = re.compile(r"self[\s-]*financ|un-?aided|self[\s-]*supporting", re.I)
AIDED_TXT = re.compile(r"grant[\s-]*in[\s-]*aid|\baided\b", re.I)
PRIVATE_TXT = re.compile(r"\bprivate\b|self[\s-]*financ(ing|ed)\s+(college|institut)", re.I)


def funding(it):
    """govt / aided / private / unknown, as the site's 'Govt / aided / private' filter uses it."""
    txt = " ".join([it.get("title", ""), it.get("excerpt", ""), " ".join(it.get("basis", []))])
    t = it.get("type", "")
    if t == "Govt-aided college":
        return "aided"
    if t in ("College recruitment portal", "Commission (govt colleges)", "Job-site listing (FacultyPlus)"):
        if AIDED_TXT.search(txt):
            return "aided"
        if PRIVATE_TXT.search(txt):
            return "private"
        return "govt" if t == "Commission (govt colleges)" else "unknown"
    return "govt"


# ---------------------------------------------------------------- open / closed
def end_of_month(d):
    nxt = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return nxt - dt.timedelta(days=1)


def status_of(it, today, recent_days):
    """Same rules as the website (assets/core.js statusOf): is the post open, and for how long?"""
    if it.get("stage") == "update":
        return "update"
    if it.get("lastDate"):
        d = (dt.date.fromisoformat(it["lastDate"]) - today).days
        return "closed" if d < 0 else "today" if d == 0 else "soon" if d <= 7 else "open"
    nd = it.get("noticeDate")
    if nd:
        n = dt.date.fromisoformat(nd)
        if it.get("noticeDatePrec") == "month":
            n = end_of_month(n)
        age = (today - n).days
        if it.get("rolling") and age <= 365:
            return "rolling"
        return "recent" if age <= recent_days else "old"
    if it.get("rolling"):
        return "rolling"
    if it.get("yearHint") and it["yearHint"] < today.year:
        return "old"
    if not it.get("baseline") and it.get("firstSeen") and (today - dt.date.fromisoformat(it["firstSeen"])).days <= 30:
        return "unknown-new"
    return "unknown"


OPEN_KEYS = {"open", "soon", "today", "rolling", "recent", "unknown-new"}


def open_now(it):
    """Shown under 'Open now': a last date still ahead, or (still on the official page and) recent."""
    st = it["_status"]
    return st in ("open", "soon", "today") or (st in OPEN_KEYS and bool(it.get("listed")))


# ---------------------------------------------------------------- merging the two checks
def merged_items(main, india):
    by_id = {}
    for d, via in ((main, "github"), (india, "india")):
        if not d:
            continue
        for it in d.get("items", []):
            x = dict(it, _checked=d.get("checkedDate"), _via=via)
            prev = by_id.get(it["id"])
            if (not prev or (x.get("lastSeen") or "") > (prev.get("lastSeen") or "") or
                    ((x.get("lastSeen") or "") == (prev.get("lastSeen") or "") and
                     (x.get("analysisVersion") or 0) > (prev.get("analysisVersion") or 0))):
                by_id[it["id"]] = x
    return list(by_id.values())


def merged_health(main, india):
    out = {}
    for h in (main or {}).get("health", []):
        out[h["name"]] = dict(h, via=h.get("via", "github"), date=(main or {}).get("checkedDate"))
    for h in (india or {}).get("health", []):
        prev = out.get(h["name"])
        if not prev or h.get("ok") or not prev.get("ok"):
            out[h["name"]] = dict(h, via="india", date=(india or {}).get("checkedDate"))
    return list(out.values())


def canon(url):
    p = urllib.parse.urlparse(url or "")
    host = (p.hostname or "").lower()
    host = host[4:] if host.startswith("www.") else host
    path = urllib.parse.unquote(p.path).rstrip("/").lower()
    query = "" if path.endswith((".pdf", ".doc", ".docx", ".jpg", ".jpeg", ".png")) else p.query
    return f"{host}{path}?{query}" if query else f"{host}{path}"


def norm_title(t):
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def rank(it):
    """Which copy of a duplicated notice to show: still listed, an opening, dated, read, newest."""
    return (bool(it.get("listed")), it.get("stage") != "update", bool(it.get("lastDate")), bool(it.get("textRead")),
            it.get("noticeDate") or "", it.get("firstSeen") or "")


def fold_duplicates(items):
    """The same notice listed twice (on a site's home page and jobs page, on two sites, or with the
    same title on one site) becomes one card that also links to the other places."""
    parent = list(range(len(items)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    seen = {}
    for i, it in enumerate(items):
        keys = []
        for u in (it.get("doc"), it.get("url")):
            if u and re.search(r"\.(pdf|docx?|jpe?g|png)$", urllib.parse.urlparse(u).path, re.I):
                keys.append("u:" + canon(u))
        if it.get("url"):
            keys.append("u:" + canon(it["url"]) + "|" + norm_title(it.get("title"))[:60])
        nt = norm_title(it.get("title"))
        if len(nt) >= 30:
            keys.append("t:" + it.get("source", "") + "|" + nt)
        for k in keys:
            if k in seen:
                a, b = find(seen[k]), find(i)
                if a != b:
                    parent[b] = a
            else:
                seen[k] = i
    groups = {}
    for i in range(len(items)):
        groups.setdefault(find(i), []).append(items[i])
    out = []
    for g in groups.values():
        g.sort(key=rank, reverse=True)
        best = g[0]
        if len(g) > 1:
            also, places = [], set()
            for o in g[1:]:
                key = (o.get("source"), canon(o.get("url")))
                if key in places or canon(o.get("url")) == canon(best.get("url")):
                    continue
                places.add(key)
                also.append({"source": o.get("source"), "url": o.get("url"), "title": o.get("title")[:160]})
            if also:
                best["also"] = also[:6]
            best["listed"] = any(o.get("listed") for o in g)
        out.append(best)
    return out


KEEP = ("id", "title", "source", "state", "district", "type", "url", "doc", "page", "posts", "subjects", "basis",
        "stage", "lastDate", "lastDateFrom", "lastDateEst", "interview", "noticeDate", "noticeDatePrec",
        "noticeDateFrom", "rolling", "yearHint", "firstSeen", "baseline", "listed", "via", "textRead", "kind",
        "ocr", "excerpt", "facts", "readError", "fund", "verified", "row", "analysed", "also")


def compact(it):
    return {k: it[k] for k in KEEP if k in it and it[k] not in (None, "", [], {}, False)}


def build_items(main, india, openings, today):
    items = []
    for it in merged_items(main, india):
        title = it.get("title", "")
        if not it.get("verifiedRule") and not cn.is_notice(title):
            continue
        x = copy.deepcopy(it)
        if x.get("analysed") and not x.get("v5") and x.get("lastDate"):
            x.setdefault("oldLast", x["lastDate"])
        cn.refresh_dates(x, x.get("lastSeen") or today.isoformat())
        if x.get("analysisVersion") != cn.ANALYSIS_VERSION and not x.get("v5"):
            x["stage"] = x.get("stage") or cn.stage_of(title)
        if (not x.get("analysisVersion")) or len(x.get("subjects") or []) > 30:
            x["subjects"], x["analysed"] = [], False
        else:
            x["analysed"] = True
        x["listed"] = bool(x.get("lastSeen") and x.get("lastSeen") == x.get("_checked"))
        x["via"] = x.get("_via")
        x["doc"] = x.get("docUrl") if x.get("docUrl") and x.get("docUrl") != x.get("url") else ""
        x["kind"] = x.get("docKind", "")
        x["fund"] = funding(x)
        items.append(x)
    kind_to_type = {"State university": "State university", "Central university": "Central university",
                    "Central govt institute": "AIIMS / medical institute",
                    "Public Service Commission": "Commission (govt colleges)"}
    for r in (openings or {}).get("rows", []):
        x = {"id": "v-" + r["id"], "verified": True, "title": r.get("post", ""), "source": r.get("institution", ""),
             "state": r.get("state", ""), "type": kind_to_type.get(r.get("kind"), r.get("kind", "")),
             "url": r.get("notice") or r.get("apply") or r.get("source"), "page": r.get("source", ""),
             "posts": r.get("postTags") or [], "subjects": r.get("subjectTags") or [],
             "basis": [r["basis"]] if r.get("basis") else [], "lastDate": r.get("deadline") or "",
             "lastDateFrom": "checked", "noticeDate": r.get("opened") or "", "noticeDatePrec": "day",
             "noticeDateFrom": "checked", "firstSeen": "2026-11-20", "listed": True, "textRead": True,
             "analysed": True, "stage": "opening",
             "row": {k: r.get(k) for k in ("subjects", "posts", "postsNote", "pay", "advt", "hardCopy", "interview",
                                          "apply", "notice", "notes") if r.get(k) not in (None, "")}}
        x["fund"] = funding(x)
        items.append(x)
    return fold_duplicates(items)


# ---------------------------------------------------------------- the default view (site-config.json)
def in_view(it, view):
    states = set(view.get("states") or [])
    if states and it.get("state") not in states and it.get("state") != "All India":
        return False
    subs = set(view.get("subjects") or [])
    if subs:
        have = set(it.get("subjects") or [])
        if not (have & subs):
            unread = not it.get("analysed") or not it.get("textRead") or not have
            if not (view.get("includeUnread", True) and unread):
                return False
    return True


# ---------------------------------------------------------------- feed and calendar
def status_words(it, today):
    if it.get("lastDate"):
        d = (dt.date.fromisoformat(it["lastDate"]) - today).days
        when = dt.date.fromisoformat(it["lastDate"]).strftime("%-d %b %Y")
        if d < 0:
            return f"Closed (last date {when})"
        if d == 0:
            return f"Last day today ({when})"
        return f"Open for {'about ' if it.get('lastDateEst') else ''}{d} more day{'s' if d != 1 else ''} (last date {when})"
    if it.get("noticeDate"):
        return f"Last date not found; notice dated {dt.date.fromisoformat(it['noticeDate']).strftime('%-d %b %Y')}"
    return "Last date not found; open the notice"


def rss(items, cfg, today, title, name):
    site = cfg.get("siteUrl", "")
    parts = [f'<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>',
             f"<title>{escape(title)}</title><link>{escape(site)}</link>",
             "<description>Faculty posts at government universities and colleges in India, read daily from official pages.</description>",
             f"<lastBuildDate>{email.utils.format_datetime(dt.datetime.now(IST))}</lastBuildDate>"]
    for it in items[:200]:
        when = it.get("noticeDate") or it.get("firstSeen") or today.isoformat()
        pub = dt.datetime.combine(dt.date.fromisoformat(when), dt.time(6, 0), IST)
        desc = " · ".join(filter(None, [status_words(it, today), it.get("source", ""), it.get("state", ""),
                                        ", ".join(it.get("posts") or []), ", ".join(it.get("subjects") or [])[:300]]))
        parts.append(f"<item><title>{escape(it.get('title', '')[:200])}</title><link>{escape(it.get('url', ''))}</link>"
                     f"<guid isPermaLink=\"false\">{escape(it['id'])}</guid><pubDate>{email.utils.format_datetime(pub)}</pubDate>"
                     f"<description>{escape(desc)}</description></item>")
    parts.append("</channel></rss>\n")
    write_text(name, "".join(parts))


def ics_text(s):
    s = s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    out, line = [], ""
    for ch in s:            # fold long lines at 70 characters, as calendars expect
        if len((line + ch).encode("utf-8")) > 70:
            out.append(line)
            line = " "
        line += ch
    out.append(line)
    return "\r\n".join(out)


def ics(items, cfg, today, title, name):
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//faculty-jobs-india//deadlines//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", "X-WR-CALNAME:" + title, "X-PUBLISHED-TTL:PT12H"]
    for it in items:
        last = it.get("lastDate")
        if not last:
            continue
        d = dt.date.fromisoformat(last)
        if not (today - dt.timedelta(days=1) <= d <= today + dt.timedelta(days=200)):
            continue
        what = "Walk-in" if it.get("lastDateFrom") == "interview" else "Last date"
        lines += ["BEGIN:VEVENT", f"UID:{it['id']}@faculty-jobs-india", f"DTSTAMP:{stamp}",
                  f"DTSTART;VALUE=DATE:{d.strftime('%Y%m%d')}",
                  f"DTEND;VALUE=DATE:{(d + dt.timedelta(days=1)).strftime('%Y%m%d')}",
                  ics_text(f"SUMMARY:{what}: {it.get('title', '')[:120]} ({it.get('source', '')})"),
                  ics_text(f"DESCRIPTION:{it.get('url', '')}"),
                  ics_text(f"URL:{it.get('url', '')}"), "END:VEVENT"]
    lines.append("END:VCALENDAR")
    write_text(name, "\r\n".join(lines) + "\r\n")


# ---------------------------------------------------------------- monthly website check (audit.json)
def audit_summary(audit):
    """Sites whose listed address clearly isn't working as that institution's website, with a likely
    replacement when the monthly check found one."""
    if not audit:
        return None
    problems = []
    for r in audit.get("results", []):
        if r.get("check") is False:
            continue
        listed = [t for t in r.get("tests", []) if t.get("kind") == "listed"]
        if not listed or any(t.get("looksRight") for t in listed):
            continue
        t0 = listed[0]
        title = t0.get("title") or ""
        if not t0.get("ok"):
            issue = "not answering" + (": " + str(t0["error"])[:90] if t0.get("error") else "")
        elif t0.get("parked"):
            issue = "the web address is parked or for sale"
        elif t0.get("spam"):
            issue = "the web address now shows a spam / gambling site"
        elif re.search(r"suspend|account\s+expired|default\s+(web\s+)?page|index\s+of\s+/|domain\s+(has\s+)?expired", title, re.I):
            issue = "the site shows: " + title[:80]
        elif t0.get("offsite"):
            issue = "the address now leads to another website: " + (t0.get("final") or "")[:90]
        else:
            continue
        better = [t for t in r.get("tests", []) if t.get("kind") != "listed" and t.get("looksRight")]
        problems.append({"name": r["name"], "state": r.get("state", ""), "type": r.get("type", ""),
                         "current": r.get("current", ""), "issue": issue,
                         "suggestion": (better[0].get("final") or better[0].get("url")) if better else ""})
    return {"ranAt": audit.get("ranAt", ""), "checked": len(audit.get("results", [])), "problems": problems}


# ---------------------------------------------------------------- watchdog
def watchdog_problems(main, india, today):
    out = []
    md = (main or {}).get("checkedDate")
    idt = (india or {}).get("checkedDate")
    if not md or (today - dt.date.fromisoformat(md)).days >= 2:
        out.append(f"The daily check on GitHub has not finished since {md or 'it began'}. "
                   "Open the Actions tab and look at the latest 'Daily notice check' run.")
    else:
        tried = sum(1 for h in main.get("health", []) if not h.get("pending"))
        if tried and main.get("sourcesOk", 0) < 0.4 * tried:
            out.append(f"The GitHub check could read only {main.get('sourcesOk')} of {tried} official pages on {md}.")
    if not idt or (today - dt.date.fromisoformat(idt)).days >= 3:
        out.append(f"The check from India (your Mac) has not run since {idt or 'it began'}. Sites that block servers "
                   "abroad are not being read. Wake the Mac and keep it on for an hour; if it still doesn't run, "
                   "start the runner again (see the Guide page on the website).")
    return out


def github(method, path, token, **kw):
    import requests
    return requests.request(method, "https://api.github.com" + path, timeout=30,
                            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                     "X-GitHub-Api-Version": "2022-11-28"}, **kw)


def watchdog(problems, cfg):
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo or not cfg.get("failureAlerts", True):
        print("watchdog: not reporting (no token, or failureAlerts is off)")
        return
    r = github("GET", f"/repos/{repo}/issues", token, params={"state": "open", "per_page": 50, "creator": "github-actions[bot]"})
    if r.status_code != 200:
        print("watchdog: can't list issues", r.status_code, r.text[:200])
        return
    mine = [i for i in r.json() if i.get("title") == WATCH_TITLE and "pull_request" not in i]
    owner = cfg.get("owner", "")
    site = cfg.get("siteUrl", "")
    if problems:
        body = ("The automatic check found a problem:\n\n" + "\n".join("- " + p for p in problems) +
                f"\n\nThe Status page shows the details: {site}status.html\n\n"
                "This issue closes by itself once the checks are working again.")
        if mine:
            old = mine[0].get("body") or ""
            github("PATCH", f"/repos/{repo}/issues/{mine[0]['number']}", token, json={"body": body})
            if any(p.split(".")[0] not in old for p in problems):
                github("POST", f"/repos/{repo}/issues/{mine[0]['number']}/comments", token,
                       json={"body": (f"@{owner} " if owner else "") + "New problem:\n\n" + "\n".join("- " + p for p in problems)})
            print("watchdog: updated issue", mine[0]["number"])
        else:
            r = github("POST", f"/repos/{repo}/issues", token,
                       json={"title": WATCH_TITLE, "body": (f"@{owner}\n\n" if owner else "") + body})
            print("watchdog: opened issue", r.status_code)
    else:
        for i in mine:
            github("POST", f"/repos/{repo}/issues/{i['number']}/comments", token,
                   json={"body": "Fixed: both checks are running again."})
            github("PATCH", f"/repos/{repo}/issues/{i['number']}", token, json={"state": "closed"})
            print("watchdog: closed issue", i["number"])


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Build the website's data files")
    ap.add_argument("--watchdog", action="store_true", help="open/close a GitHub issue when a check stops")
    ap.add_argument("--today", default="", help="pretend today is this date (testing)")
    args = ap.parse_args()
    cfg = load("site-config.json", {}) or {}
    recent = int(cfg.get("recentDays", 45))
    main_d, india_d = load("notices.json"), load("india.json")
    today = dt.date.fromisoformat(args.today) if args.today else dt.datetime.now(IST).date()
    sources = (load("sources.json", {}) or {}).get("sources", [])
    items = build_items(main_d, india_d, load("openings.json"), today)
    for it in items:
        it["_status"] = status_of(it, today, recent)
    health = merged_health(main_d, india_d)
    for h in health:
        h["offline"] = (h.get("error") or "").startswith("Website offline")

    def newest(it):
        return it.get("noticeDate") or ("" if it.get("baseline") else it.get("firstSeen") or "")

    items.sort(key=lambda it: (newest(it), it.get("firstSeen") or "", it.get("source") or ""), reverse=True)
    checks = {}
    for k, d in (("main", main_d), ("india", india_d)):
        if d:
            checks[k] = {x: d.get(x) for x in ("checkedAt", "checkedDate", "sourcesOk", "sourcesTotal", "newToday",
                                               "analysedToday", "waitingToBeRead")}
    counts = {}
    for it in items:
        counts[it["_status"]] = counts.get(it["_status"], 0) + 1
    view = cfg.get("myView") or {}
    jobs = {
        "builtAt": dt.datetime.now(IST).isoformat(timespec="seconds"),
        "today": today.isoformat(),
        "recentDays": recent,
        "checks": checks,
        "sites": {"ok": sum(1 for h in health if h.get("ok")), "total": len(health),
                  "offline": sum(1 for h in health if h.get("offline")),
                  "blocked": sum(1 for h in health if not h.get("ok") and not h.get("offline") and not h.get("pending"))},
        "myView": view,
        "subjectNames": (main_d or india_d or {}).get("subjectNames") or [n for n, _p, _s in cn.SUBJECTS],
        "postNames": (main_d or india_d or {}).get("postNames") or [n for n, _r in cn.POSTS],
        "watch": (load("watch.json", {}) or {}).get("rows", []),
        "items": [],
    }
    # data/jobs.json: what the site shows first (open now, or closed in the last three weeks);
    # data/archive.json: everything else (older, closed, updates for applicants), loaded only when asked for.
    recent_cut = (today - dt.timedelta(days=21)).isoformat()
    first, rest = [], []
    for it in items:
        keep = open_now(it) or (it["_status"] in ("closed", "today") and (it.get("lastDate") or "") >= recent_cut)
        (first if keep else rest).append(compact(it))
    jobs["items"] = first
    jobs["archiveCount"] = len(rest)
    save("data/jobs.json", jobs)
    save("data/archive.json", {"builtAt": jobs["builtAt"], "items": rest})

    open_items = [it for it in items if open_now(it)]
    mine = [it for it in open_items if in_view(it, view)]
    rss(open_items, cfg, today, "Faculty jobs — government universities & colleges (India)", "feed.xml")
    rss(mine, cfg, today, "Faculty jobs — " + (view.get("label") or "my view"), "feed-mine.xml")
    by_deadline = sorted(open_items, key=lambda it: it.get("lastDate") or "9999")
    ics(by_deadline, cfg, today, "Faculty job last dates (India)", "deadlines.ics")
    ics([it for it in by_deadline if in_view(it, view)], cfg, today, "Faculty job last dates — " + (view.get("label") or "my view"),
        "deadlines-mine.ics")

    # history: one line a day
    hist = load("data/history.json", []) or []
    hist = [h for h in hist if h.get("date") != today.isoformat()]
    hist.append({"date": today.isoformat(),
                 "mainOk": (main_d or {}).get("sourcesOk"), "mainTotal": (main_d or {}).get("sourcesTotal"),
                 "mainDate": (main_d or {}).get("checkedDate"),
                 "indiaOk": (india_d or {}).get("sourcesOk"), "indiaTotal": (india_d or {}).get("sourcesTotal"),
                 "indiaDate": (india_d or {}).get("checkedDate"),
                 "open": len(open_items), "withDate": sum(1 for it in open_items if it.get("lastDate")),
                 "new": sum(1 for it in items if newest(it) >= (today - dt.timedelta(days=1)).isoformat()),
                 "notices": len(items)})
    hist = sorted(hist, key=lambda h: h["date"])[-400:]
    save("data/history.json", hist)

    problems = watchdog_problems(main_d, india_d, today)
    by_source = {}
    for it in open_items:
        if it.get("stage") != "update":
            by_source[it.get("source", "")] = by_source.get(it.get("source", ""), 0) + 1
    status = {
        "builtAt": jobs["builtAt"], "today": today.isoformat(), "checks": checks, "counts": counts,
        "openNow": len(open_items), "inView": len(mine), "health": health,
        "sources": len([s for s in sources if s.get("check", True) and s.get("url")]),
        "audit": audit_summary(load("audit.json")), "history": hist[-60:], "problems": problems,
        "openBySource": by_source,
    }
    save("data/status.json", status)
    print(f"Built {len(items)} notices ({len(open_items)} open now, {len(mine)} in the default view); "
          f"statuses {counts}; problems: {problems or 'none'}")
    if args.watchdog:
        try:
            watchdog(problems, cfg)
        except Exception as e:  # noqa: BLE001
            print("watchdog failed:", e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
