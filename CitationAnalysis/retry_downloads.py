#!/usr/bin/env python3
"""
重新跑 PDF 下载，只处理缺 PDF 且没有 _missing.txt 的引文。
用法: python retry_downloads.py [PAPER_Paper_1 PAPER_Paper_2 ...]
不传参数则处理所有 PAPER_* 目录。
"""
import os
import sys
import glob
import json
import re
import time
import requests
from bs4 import BeautifulSoup
from common import load_citation_info, retry

# ─── 复用 paper_downloader 里的下载函数 ───

class PDFDownloadException(Exception):
    def __init__(self, message, content):
        super().__init__(message)
        self.content = content

def getURL(url):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }
    return requests.get(url, headers=headers, timeout=60)

def download_pdf_file(url, file_name):
    response = getURL(url)
    response.raise_for_status()
    if not response.content.startswith(b'%PDF'):
        raise PDFDownloadException("Downloaded content is not a PDF file.", response.content)
    with open(file_name, 'wb') as f:
        f.write(response.content)
    print(f"  ✓ Downloaded from {url}")

def dl_gscholar(c, fn):
    url = c.get('DownloadLink', 'No Link')
    if url == "No Link": return False
    download_pdf_file(url, fn); return True

def dl_semscholar(c, fn):
    oa = c.get('SemScholar_openAccessPdf')
    if not isinstance(oa, dict): return False
    url = oa.get('url', '')
    if not url: return False
    download_pdf_file(url, fn); return True

def dl_arxiv(c, fn):
    url = c.get('PageLink', '')
    if "arxiv.org/abs" in url:
        download_pdf_file(url.replace("arxiv.org/abs", "arxiv.org/pdf"), fn); return True
    ext = c.get('SemScholar_externalIds', {})
    if isinstance(ext, dict) and ext.get('ArXiv'):
        download_pdf_file(f"https://arxiv.org/pdf/{ext['ArXiv']}", fn); return True
    return False

def dl_ieee(c, fn):
    url = c.get('PageLink', '')
    if "ieeexplore.ieee.org/abstract/document/" not in url: return False
    m = re.search(r'document/(\d+)', url)
    if not m: return False
    download_pdf_file(f"https://ieeexplore.ieee.org/stampPDF/getPDF.jsp?tp=&arnumber={m.group(1)}", fn); return True

def dl_acm(c, fn):
    url = c.get('PageLink', '')
    if "dl.acm.org/doi/abs" in url:
        url = url.replace("dl.acm.org/doi/abs", "dl.acm.org/doi/pdf")
    elif "dl.acm.org/doi/pdf" not in url:
        return False
    download_pdf_file(url, fn); return True

def dl_springer(c, fn):
    url = c.get('PageLink', '')
    if "link.springer.com/article" not in url and "link.springer.com/chapter" not in url:
        return False
    resp = getURL(url)
    soup = BeautifulSoup(resp.text, 'html.parser')
    for cls in ('c-pdf-container', 'c-article-access-provider'):
        div = soup.find('div', class_=cls)
        if div:
            a = div.find('a', href=True)
            if a:
                download_pdf_file("http://link.springer.com" + a['href'], fn); return True
    return False

DOWNLOADERS = [dl_gscholar, dl_semscholar, dl_arxiv, dl_ieee, dl_acm, dl_springer]

def try_all(citation, file_name):
    errors = []
    for dl in DOWNLOADERS:
        try:
            if dl(citation, file_name):
                return
        except Exception as e:
            errors.append(f"{dl.__name__}: {e}")
            if isinstance(e, PDFDownloadException):
                fail_html = file_name.replace(".pdf", f"_{dl.__name__}_failed.html")
                with open(fail_html, 'wb') as f:
                    f.write(e.content)
    raise Exception("All downloaders failed: " + "; ".join(errors) if errors else "No downloader applicable")

# ─── main ───

def process_dir(paper_id):
    jsons = sorted(glob.glob(f"{paper_id}/Citation_*.json"),
                   key=lambda x: int(re.search(r'Citation_(\d+)', x).group(1)))
    total = len(jsons)
    downloaded = 0; skipped = 0; failed = 0

    for jf in jsons:
        idx = int(re.search(r'Citation_(\d+)', jf).group(1))
        pdf = f"{paper_id}/Citation_{idx}.pdf"
        missing = f"{paper_id}/Citation_{idx}_missing.txt"

        if os.path.exists(pdf):
            skipped += 1; continue
        if os.path.exists(missing):
            skipped += 1; continue

        citation = json.load(open(jf, encoding='utf-8'))
        title = citation.get('Title', '?')
        print(f"[{idx}/{total}] {title[:60]}")
        try:
            retry(lambda: try_all(citation, pdf), max_retries=1, delay=3)
            downloaded += 1
        except Exception as e:
            msg = f"Failed: {e}"
            print(f"  ✗ {msg[:120]}")
            with open(missing, 'w') as f:
                f.write(msg)
            failed += 1
        time.sleep(0.5)

    print(f"\n{paper_id}: {total} total | +{downloaded} downloaded | {skipped} skipped | {failed} failed\n")


if __name__ == "__main__":
    dirs = sys.argv[1:] if len(sys.argv) > 1 else sorted(glob.glob("PAPER_Paper_*"))
    for d in dirs:
        if os.path.isdir(d):
            print(f"\n{'='*60}")
            print(f"Processing {d}")
            print(f"{'='*60}")
            process_dir(d)
