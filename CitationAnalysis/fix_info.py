#!/usr/bin/env python3
"""用 Semantic Scholar API 补全 info.json 中缺失的 Authors/Year/Venue 信息。"""
import json, glob, os, requests, time
from fuzzywuzzy import fuzz

API = "https://api.semanticscholar.org/graph/v1/paper/search/match"
FIELDS = "title,authors,venue,year,externalIds"

for info_path in sorted(glob.glob("PAPER_Paper_*/info.json")):
    data = json.load(open(info_path, encoding="utf-8"))
    if data.get("Authors") and data.get("Year"):
        print(f"SKIP {info_path} (already complete)")
        continue

    title = data["Title"]
    print(f"FIX  {info_path}: {title[:60]}...")

    try:
        resp = requests.get(API, params={"query": title, "fields": FIELDS}, timeout=30)
        if resp.status_code == 404:
            print("  Not found on Semantic Scholar")
            continue
        resp.raise_for_status()
        results = resp.json().get("data", [])
    except Exception as e:
        print(f"  API error: {e}")
        continue

    if not results:
        print("  No results")
        continue

    # 模糊匹配选最佳
    best = max(results, key=lambda r: fuzz.ratio(title.lower(), r.get("title", "").lower()))
    sim = fuzz.ratio(title.lower(), best.get("title", "").lower())
    print(f"  Best match (sim={sim}): {best.get('title', '')[:60]}")

    if sim < 60:
        print("  Similarity too low, skipping")
        continue

    authors = [a["name"] for a in best.get("authors", [])]
    year = best.get("year", 0) or 0
    venue = best.get("venue", "") or ""

    data["Authors"] = authors
    data["Year"] = year
    data["Venue"] = venue

    with open(info_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"  Updated: Authors={authors}, Year={year}, Venue={venue}")
    time.sleep(1)
